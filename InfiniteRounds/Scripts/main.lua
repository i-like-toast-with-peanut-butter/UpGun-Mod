--[[
    InfiniteRounds - UpGun custom lobby mod (UE4SS Lua)
    ---------------------------------------------------------------------------
    What it does
      Custom lobbies store their rules in an AUpGunDeathmatchSettings actor
      (lobby: AUpGunLobbyGameState.SelectedGameModeSettings, match:
      AUpGunDeathmatchGameMode.DeathmatchSettings). The round ("score") limit
      is the uint8 field `RoundCount` (offset 0x321; `LifeCount` is at 0x320).

      The match end condition is enforced natively by
          AUpGunDeathmatchGameMode::IsOutOfRounds():
              return DeathmatchGameState->Round >= DeathmatchSettings->RoundCount;
      and BeginRound() calls EndGame() when that returns true.
      (IsRoundInfinite() is a different thing: it only means RoundTime <= 1.0,
      i.e. no round countdown timer.)

      Both sides of the comparison are uint8, so the legal, sensible range for
      RoundCount is 1..255:
        * 0 would end the match immediately (Round 0 >= 0),
        * 255 is the highest limit the game can represent.
      (GunGame's BP_Settings_GunGame_C derives from AUpGunDeathmatchSettings,
      so the same field drives both modes.)

    What this mod does
      * Clamps RoundCount into [1, 255] everywhere it is used (lobby settings,
        match settings, freshly spawned actors and class defaults). It does NOT
        force a specific value: pick any round count from 1 to 255 in the lobby
        UI (e.g. 15, 30, 40, 255) and the mod leaves it alone.
      * Raises the lobby's rounds counter widget (Button_Compteur_rounds) Max to
        255 and Min to at least 1, so the game's +/- buttons can actually reach
        values like 30 or 40 (the stock UI range is narrower) and can never
        select 0. If the widget ends up out of range, it is pulled back to the
        nearest legal value.
      * A lightweight 500 ms poll re-applies this, so widget re-initialisation
        or freshly spawned settings never slip outside the range.
--]]

local MOD_NAME = "InfiniteRounds"
local MIN_ROUNDS = 1            -- 0 ends the match immediately (Round 0 >= 0)
local MAX_ROUNDS = 255          -- uint8 maximum
local POLL_INTERVAL_MS = 500

local function log(message)
    print(string.format("[%s] %s\n", MOD_NAME, message))
end

local function clamp(value, low, high)
    if value < low then
        return low
    end
    if value > high then
        return high
    end
    return value
end

local function is_valid(obj)
    if obj == nil then
        return false
    end
    local ok, result = pcall(function()
        return obj:IsValid() and not obj:HasAnyInternalFlags(EInternalObjectFlags.PendingKill)
    end)
    return ok and result == true
end

local function describe(obj)
    local ok, name = pcall(function()
        return obj:GetFullName()
    end)
    if ok and type(name) == "string" then
        return name
    end
    return tostring(obj)
end

--------------------------------------------------------------------------------
-- Settings: clamp RoundCount into [1, 255], never override a valid choice
--------------------------------------------------------------------------------
local function enforce_round_count(settings, origin)
    if not is_valid(settings) then
        return
    end

    local ok_read, current = pcall(function()
        return settings.RoundCount
    end)
    if not ok_read or type(current) ~= "number" then
        return
    end

    local target = clamp(current, MIN_ROUNDS, MAX_ROUNDS)
    if target == current then
        return -- already a legal value chosen by the host (e.g. 30, 40, 255...)
    end

    local ok_write, err = pcall(function()
        settings.RoundCount = target
    end)
    if not ok_write then
        log(string.format("Could not clamp RoundCount on %s (%s): %s", describe(settings), origin, tostring(err)))
        return
    end

    local ok_verify, new_value = pcall(function()
        return settings.RoundCount
    end)
    log(string.format("RoundCount %d out of range -> clamped to %s on %s [%s]",
        current, tostring(ok_verify and new_value or "?"), describe(settings), origin))
end

--------------------------------------------------------------------------------
-- Lobby UI: allow 1..255 on the rounds counter (Button_Compteur_rounds)
--------------------------------------------------------------------------------
local function patch_settings_widget(widget, class_name)
    local ok_counter, counter = pcall(function()
        return widget.Button_Compteur_rounds
    end)
    if not ok_counter or not is_valid(counter) then
        return
    end

    local ok_max, max_value = pcall(function() return counter.Max end)
    local ok_min, min_value = pcall(function() return counter.Min end)
    local ok_val, value = pcall(function() return counter.Compteur end)
    if not ok_max or not ok_min or not ok_val
        or type(max_value) ~= "number" or type(min_value) ~= "number" or type(value) ~= "number" then
        return
    end

    local notes = {}

    -- 1) Widen the allowed range: Min >= 1, Max = 255.
    if min_value < MIN_ROUNDS then
        pcall(function() counter.Min = MIN_ROUNDS end)
        notes[#notes + 1] = string.format("Min %d->%d", min_value, MIN_ROUNDS)
        min_value = MIN_ROUNDS
    end
    if max_value < MAX_ROUNDS then
        pcall(function() counter.Max = MAX_ROUNDS end)
        notes[#notes + 1] = string.format("Max %d->%d", max_value, MAX_ROUNDS)
        max_value = MAX_ROUNDS
    end

    -- 2) Only touch the selected value if it is outside the legal range.
    local target = clamp(value, MIN_ROUNDS, MAX_ROUNDS)
    if target ~= value then
        local ok_update = pcall(function()
            counter:UpdateValue(target)
        end)
        if not ok_update then
            pcall(function()
                counter.Compteur = target
                counter:FormatText()
            end)
        end
        -- Whatever UpdateValue did (or if it failed), make sure the fields stick.
        pcall(function()
            if counter.Max < MAX_ROUNDS then
                counter.Max = MAX_ROUNDS
            end
            if counter.Compteur ~= target then
                counter.Compteur = target
                counter:FormatText()
            end
        end)
        notes[#notes + 1] = string.format("Compteur %d->%d", value, target)
    end

    if #notes > 0 then
        local ok_now, now_value = pcall(function() return counter.Compteur end)
        log(string.format("Lobby rounds counter on %s: %s (now %s)",
            class_name, table.concat(notes, ", "), tostring(ok_now and now_value or "?")))
    end
end

--------------------------------------------------------------------------------
-- Periodic scan
--------------------------------------------------------------------------------
local function scan()
    -- 1) Lobby game state -> selected / active game mode settings actor
    local lobby_states = FindAllOf("AUpGunLobbyGameState")
    if lobby_states then
        for _, lobby_gs in ipairs(lobby_states) do
            if is_valid(lobby_gs) then
                local ok_selected, selected = pcall(function() return lobby_gs.SelectedGameModeSettings end)
                if ok_selected then
                    enforce_round_count(selected, "Lobby.SelectedGameModeSettings")
                end
                local ok_active, active = pcall(function() return lobby_gs.GameModeSettings end)
                if ok_active then
                    enforce_round_count(active, "Lobby.GameModeSettings")
                end
            end
        end
    end

    -- 2) Deathmatch / GunGame game mode (GunGame derives from Deathmatch)
    local game_modes = FindAllOf("AUpGunDeathmatchGameMode")
    if game_modes then
        for _, game_mode in ipairs(game_modes) do
            if is_valid(game_mode) then
                local ok_settings, settings = pcall(function() return game_mode.DeathmatchSettings end)
                if ok_settings then
                    enforce_round_count(settings, "GameMode.DeathmatchSettings")
                end
                local ok_base_settings, base_settings = pcall(function() return game_mode.GameSettings end)
                if ok_base_settings then
                    enforce_round_count(base_settings, "GameMode.GameSettings")
                end
                local ok_gs, dm_gs = pcall(function() return game_mode.DeathmatchGS end)
                if ok_gs and is_valid(dm_gs) then
                    local ok_gs_settings, gs_settings = pcall(function() return dm_gs.GameModeSettings end)
                    if ok_gs_settings then
                        enforce_round_count(gs_settings, "GameState.GameModeSettings")
                    end
                end
            end
        end
    end

    -- 3) Every settings actor instance (covers freshly spawned ones + class defaults)
    local all_settings = FindAllOf("AUpGunDeathmatchSettings")
    if all_settings then
        for _, settings in ipairs(all_settings) do
            enforce_round_count(settings, "AUpGunDeathmatchSettings")
        end
    end

    -- 4) Lobby match-settings widgets (widen the rounds counter range to 1..255)
    for _, widget_class in ipairs({ "WID_MatchSettings_Deathmatch_C", "WID_MatchSettings_GunGame_C" }) do
        local widgets = FindAllOf(widget_class)
        if widgets then
            for _, widget in ipairs(widgets) do
                if is_valid(widget) then
                    patch_settings_widget(widget, widget_class)
                end
            end
        end
    end
end

--------------------------------------------------------------------------------
-- Entry point
--------------------------------------------------------------------------------
log(string.format("Loaded. Clamping lobby RoundCount to %d..%d (no forced value).", MIN_ROUNDS, MAX_ROUNDS))

-- Run once right away, then keep enforcing (widget can reset its range on Construct).
local ok_initial, err_initial = pcall(scan)
if not ok_initial then
    log("Initial scan error: " .. tostring(err_initial))
end

LoopAsync(POLL_INTERVAL_MS, function()
    local ok, err = pcall(scan)
    if not ok then
        log("Scan error: " .. tostring(err))
    end
end)
