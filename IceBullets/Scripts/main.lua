--[[
    IceBullets - UpGun "ice bullets" mod (UE4SS Lua)
    ---------------------------------------------------------------------------
    Like the game's fire bullets, except that instead of burning damage every
    rifle bullet that hits an enemy chills them: their movement speed drops to
    SLOW_FACTOR of normal for CHILL_SECONDS (refreshed by every hit), so you can
    catch up to them or line up an easier shot.

    Verified from the game's headers / binary:
      * BP_Weapon_RifleProjectile_C is the bullet actor and has the same special
        bullet pattern as fire: IsFire / Skill_Fire(Actor) / ExtractSkills(),
        plus Shooter_UpGunBaseCharacter (who fired it) and OverrideColor /
        BulletColor (tint). Its CollisionSphere ComponentHit bound event
        receives OtherActor (the actor that was hit).
      * Player movement speed comes from the replicated GAS attribute
        UUpGunBaseCharacterAttributeSet.WalkSpeed (0x98) - GetWalkSpeed() returns
        its CurrentValue and OnRep_WalkSpeed pushes replicated changes into the
        ability system (CrouchSpeed is at 0xA8). CharacterMovement.MaxWalkSpeed /
        MaxWalkSpeedCrouched are also written so the slow holds even if the
        Blueprint reads the attribute only once.

    What this mod does
      * Server / host authoritative: when a player's rifle bullet hits another
        player (not the shooter), the victim's original speeds are snapshotted
        and replaced with slowed ones:
              WalkSpeed   BaseValue / CurrentValue  *= SLOW_FACTOR
              CrouchSpeed BaseValue / CurrentValue  *= SLOW_FACTOR
              CharacterMovement.MaxWalkSpeed        *= SLOW_FACTOR
              CharacterMovement.MaxWalkSpeedCrouched*= SLOW_FACTOR
        Because the attribute is replicated, the slowed player really moves
        slower on every machine. Every further hit refreshes the timer. After
        CHILL_SECONDS without a hit, or as soon as the victim dies, the exact
        original values are restored.
      * Cosmetic (every client): bullets are tinted ice-blue through
        OverrideColor / BulletColor + GenerateColor()/SetupVFX().

    Scope: Server (Host). Only the host needs the mod for the slow to work (the
    slowed attribute replicates to vanilla clients too). The blue bullet tint
    is client-side eye-candy: it shows on machines that also run the mod (UpGun
    Launcher installs it for everyone, so friends see it too).

    Notes
      * Global for now: every player's rifle bullets chill. Turn the IceBullets
        switch off in UpGun Launcher to disable the effect completely.
      * Tuning lives in the constants below (SLOW_FACTOR, CHILL_SECONDS).
      * Everything is wrapped in pcall; failures are logged as [IceBullets] in
        ue4ss\UE4SS.log and never break normal bullet hits.
--]]

local MOD_NAME = "IceBullets"

-- Tuning ------------------------------------------------------------------
local SLOW_FACTOR = 0.55      -- 0.55 = enemies move at 55% speed (45% slower)
local CHILL_SECONDS = 2.5     -- duration after the last hit
local TICK_MS = 100           -- server polling / expiry resolution
local MIN_SPEED = 50.0        -- never slow a movement value below this
local TINT_BULLETS = true     -- ice-blue bullet tint (cosmetic, client-side)
local ICE_R, ICE_G, ICE_B = 0.35, 0.75, 1.0

-- Game class / function names (from the UpGun headers + Lua type dump) ------
local PROJECTILE_CLASS = "BP_Weapon_RifleProjectile_C"
local HIT_EVENT_FN = "BndEvt__BP_Weapon_RifleProjectile_CollisionSphere_K2Node_ComponentBoundEvent_0_ComponentHitSignature__DelegateSignature"
local BOUNCE_EVENT_FN = "BndEvt__BP_Weapon_RifleProjectile_ProjectileMovement_K2Node_ComponentBoundEvent_1_OnProjectileBounceDelegate__DelegateSignature"
local BEGIN_PLAY_FN = "ReceiveBeginPlay"
local BASE_CHARACTER_CLASS_PATH = "/Script/UpGun.UpGunBaseCharacter"

local CHILL_TICKS = math.max(1, math.floor(CHILL_SECONDS * 1000 / TICK_MS + 0.5))

-- State ---------------------------------------------------------------------
local tick_count = 0
local chilled = {}            -- [PlayerState full name] = entry
local hooks_installed = false
local hook_attempts = 0
local base_character_class = nil
local stats = { chills = 0, refreshes = 0, restores = 0, skipped = 0, errors = 0 }

-- Helpers -------------------------------------------------------------------
local function log(message)
    print(string.format("[%s] %s\n", MOD_NAME, message))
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

local function unwrap(param)
    -- Hook parameters arrive as RemoteUnrealParam wrappers; plain values are returned as-is.
    if param == nil then
        return nil
    end
    local ok, value = pcall(function()
        return param:get()
    end)
    if ok then
        return value
    end
    return param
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

local function player_label(ps)
    local ok, name = pcall(function()
        local value = ps:GetPlayerName()
        if type(value) == "string" then
            return value
        end
        if value ~= nil then
            return value:ToString()
        end
        return nil
    end)
    if ok and type(name) == "string" and #name > 0 then
        return name
    end
    return describe(ps)
end

local function is_authority(actor)
    local ok, value = pcall(function()
        return actor:HasAuthority()
    end)
    if ok then
        return value == true
    end
    -- ENetRole::ROLE_Authority == 3
    local ok_role, role = pcall(function()
        return actor.Role
    end)
    if ok_role then
        return role == 3 or tostring(role):find("Authority") ~= nil
    end
    return false
end

local function is_player_character(actor)
    if actor == nil then
        return false
    end
    if base_character_class == nil or not is_valid(base_character_class) then
        base_character_class = StaticFindObject(BASE_CHARACTER_CLASS_PATH)
    end
    if base_character_class ~= nil and is_valid(base_character_class) then
        local ok, result = pcall(function()
            return actor:IsA(base_character_class)
        end)
        if ok then
            return result == true
        end
    end
    -- Fallback if the class lookup is unavailable: a player character exposes UpGunPlayerState.
    local ok_ps, ps = pcall(function()
        return actor.UpGunPlayerState
    end)
    return ok_ps and is_valid(ps)
end

--------------------------------------------------------------------------------
-- Speed attributes (GAS WalkSpeed / CrouchSpeed) + CharacterMovement fallback
--------------------------------------------------------------------------------
-- Writes BaseValue and CurrentValue of an FGameplayAttributeData property and
-- verifies the write by reading it back. Returns (ok, error_message_or_nil).
local function set_speed_attribute(attr_set, crouch, base_value, current_value)
    local ok, err = pcall(function()
        local data
        if crouch then
            data = attr_set.CrouchSpeed
        else
            data = attr_set.WalkSpeed
        end
        data.BaseValue = base_value
        data.CurrentValue = current_value
        if crouch then
            attr_set.CrouchSpeed = data
        else
            attr_set.WalkSpeed = data
        end
    end)
    if not ok then
        return false, tostring(err)
    end
    local ok_read, actual = pcall(function()
        local data
        if crouch then
            data = attr_set.CrouchSpeed
        else
            data = attr_set.WalkSpeed
        end
        return data.CurrentValue
    end)
    if ok_read and type(actual) == "number" and math.abs(actual - current_value) > 0.05 then
        return false, string.format("read-back %.2f, wanted %.2f", actual, current_value)
    end
    return true, nil
end

local function set_movement_speeds(character, max_walk, max_crouch)
    if not is_valid(character) then
        return false, "character no longer valid"
    end
    local ok, err = pcall(function()
        local move = character.CharacterMovement
        if move == nil or not move:IsValid() then
            error("CharacterMovement unavailable")
        end
        if type(max_walk) == "number" then
            move.MaxWalkSpeed = max_walk
        end
        if type(max_crouch) == "number" then
            move.MaxWalkSpeedCrouched = max_crouch
        end
    end)
    if not ok then
        return false, tostring(err)
    end
    return true, nil
end

local function write_entry_speeds(entry, values)
    local ok_walk, err_walk = set_speed_attribute(entry.attr_set, false, values.ws_base, values.ws_cur)
    local ok_crouch, err_crouch = true, nil
    if values.cs_base ~= nil and values.cs_cur ~= nil then
        ok_crouch, err_crouch = set_speed_attribute(entry.attr_set, true, values.cs_base, values.cs_cur)
    end
    local ok_move, err_move = true, nil
    if values.max_walk ~= nil then
        ok_move, err_move = set_movement_speeds(entry.char, values.max_walk, values.max_crouch)
    end
    return ok_walk, err_walk, ok_crouch, err_crouch, ok_move, err_move
end

local function snapshot_and_slow(victim, ps)
    local attr_set = ps.BaseCharacterAttributeSet
    if attr_set == nil or not is_valid(attr_set) then
        return nil, "attribute set not ready"
    end

    local ok_ws, ws = pcall(function()
        return attr_set.WalkSpeed
    end)
    if not ok_ws or ws == nil then
        return nil, "WalkSpeed attribute unavailable"
    end
    local ws_base, ws_cur = ws.BaseValue, ws.CurrentValue
    if type(ws_base) ~= "number" or type(ws_cur) ~= "number" or ws_base < 10 or ws_cur < 10 then
        return nil, string.format("WalkSpeed not ready (base=%s current=%s)", tostring(ws_base), tostring(ws_cur))
    end

    local cs_base, cs_cur = nil, nil
    pcall(function()
        local cs = attr_set.CrouchSpeed
        if cs ~= nil and type(cs.BaseValue) == "number" and type(cs.CurrentValue) == "number"
            and cs.BaseValue >= 10 and cs.CurrentValue >= 10 then
            cs_base, cs_cur = cs.BaseValue, cs.CurrentValue
        end
    end)

    local max_walk, max_crouch = nil, nil
    pcall(function()
        local move = victim.CharacterMovement
        if move ~= nil and move:IsValid() then
            if type(move.MaxWalkSpeed) == "number" and move.MaxWalkSpeed >= 10 then
                max_walk = move.MaxWalkSpeed
            end
            if type(move.MaxWalkSpeedCrouched) == "number" and move.MaxWalkSpeedCrouched >= 10 then
                max_crouch = move.MaxWalkSpeedCrouched
            end
        end
    end)

    local slow_walk_base = math.max(MIN_SPEED, ws_base * SLOW_FACTOR)
    local slow_walk_cur = math.max(MIN_SPEED, ws_cur * SLOW_FACTOR)

    local entry = {
        char = victim,
        ps = ps,
        attr_set = attr_set,
        orig = {
            ws_base = ws_base,
            ws_cur = ws_cur,
            cs_base = cs_base,
            cs_cur = cs_cur,
            max_walk = max_walk,
            max_crouch = max_crouch,
        },
        slow = {
            ws_base = slow_walk_base,
            ws_cur = slow_walk_cur,
            cs_base = cs_base and math.max(MIN_SPEED, cs_base * SLOW_FACTOR) or nil,
            cs_cur = cs_cur and math.max(MIN_SPEED, cs_cur * SLOW_FACTOR) or nil,
            max_walk = max_walk and math.max(MIN_SPEED, max_walk * SLOW_FACTOR) or nil,
            max_crouch = max_crouch and math.max(MIN_SPEED, max_crouch * SLOW_FACTOR) or nil,
        },
        expires = tick_count + CHILL_TICKS,
    }
    return entry, nil
end

local function restore_entry(key, entry, reason)
    local ok_walk, err_walk = true, nil
    if is_valid(entry.attr_set) then
        ok_walk, err_walk = set_speed_attribute(entry.attr_set, false, entry.orig.ws_base, entry.orig.ws_cur)
        if entry.orig.cs_base ~= nil and entry.orig.cs_cur ~= nil then
            set_speed_attribute(entry.attr_set, true, entry.orig.cs_base, entry.orig.cs_cur)
        end
    end
    set_movement_speeds(entry.char, entry.orig.max_walk, entry.orig.max_crouch)

    stats.restores = stats.restores + 1
    local who = is_valid(entry.ps) and player_label(entry.ps) or key
    log(string.format("Chill ended (%s) on %s - speed restored %.0f -> %.0f%s",
        reason, who,
        entry.slow.ws_cur or 0, entry.orig.ws_cur,
        ok_walk and "" or (" [restore error: " .. tostring(err_walk) .. "]")))
end

local function apply_chill(victim, ps)
    local key = describe(ps)
    local entry = chilled[key]

    if entry ~= nil then
        if entry.char == victim and entry.ps == ps then
            -- Already chilled: refresh the timer and re-assert the slowed speeds.
            entry.expires = tick_count + CHILL_TICKS
            write_entry_speeds(entry, entry.slow)
            stats.refreshes = stats.refreshes + 1
            return
        end
        restore_entry(key, entry, "character changed")
        chilled[key] = nil
        entry = nil
    end

    local new_entry, reason = snapshot_and_slow(victim, ps)
    if new_entry == nil then
        stats.skipped = stats.skipped + 1
        if stats.skipped <= 3 then
            log("Could not chill " .. key .. ": " .. tostring(reason))
        end
        return
    end

    chilled[key] = new_entry
    local ok_walk, err_walk, ok_crouch, err_crouch, ok_move, err_move = write_entry_speeds(new_entry, new_entry.slow)
    stats.chills = stats.chills + 1

    local parts = {}
    parts[#parts + 1] = string.format("WalkSpeed %.0f -> %.0f", new_entry.orig.ws_cur, new_entry.slow.ws_cur)
    if new_entry.orig.cs_cur ~= nil then
        parts[#parts + 1] = string.format("CrouchSpeed %.0f -> %.0f", new_entry.orig.cs_cur, new_entry.slow.cs_cur)
    end
    if new_entry.orig.max_walk ~= nil then
        parts[#parts + 1] = string.format("MaxWalkSpeed %.0f -> %.0f", new_entry.orig.max_walk, new_entry.slow.max_walk)
    end
    if not ok_walk then
        parts[#parts + 1] = "WalkSpeed attr FAILED: " .. tostring(err_walk)
    end
    if not ok_crouch then
        parts[#parts + 1] = "CrouchSpeed attr FAILED: " .. tostring(err_crouch)
    end
    if not ok_move then
        parts[#parts + 1] = "CharacterMovement FAILED: " .. tostring(err_move)
    end

    log(string.format("Chilled %s: %s for %.1fs", player_label(ps), table.concat(parts, ", "), CHILL_SECONDS))
end

--------------------------------------------------------------------------------
-- Server tick: hook installation + chill expiry
--------------------------------------------------------------------------------
local function process_tick()
    tick_count = tick_count + 1

    for key, entry in pairs(chilled) do
        local ps_valid = is_valid(entry.ps)
        local char_valid = is_valid(entry.char)
        local dead = false
        if char_valid then
            local ok_dead, value = pcall(function()
                return entry.char.bIsDead
            end)
            dead = ok_dead and value == true
        end

        if not ps_valid then
            restore_entry(key, entry, "player state gone")
            chilled[key] = nil
        elseif dead or not char_valid then
            restore_entry(key, entry, "died")
            chilled[key] = nil
        elseif tick_count >= entry.expires then
            restore_entry(key, entry, "expired")
            chilled[key] = nil
        end
    end
end

--------------------------------------------------------------------------------
-- Bullet hooks (BP_Weapon_RifleProjectile_C)
--------------------------------------------------------------------------------
local function tint_projectile(self_param)
    if not TINT_BULLETS then
        return
    end
    local proj = unwrap(self_param)
    if proj == nil or not is_valid(proj) then
        return
    end
    local ok_colors = pcall(function()
        local override = proj.OverrideColor
        override.R = ICE_R
        override.G = ICE_G
        override.B = ICE_B
        override.A = 1.0
        proj.OverrideColor = override

        local base = proj.BulletColor
        base.R = ICE_R
        base.G = ICE_G
        base.B = ICE_B
        base.A = 1.0
        proj.BulletColor = base
    end)
    if not ok_colors then
        return
    end
    pcall(function() proj:GenerateColor() end)
    pcall(function() proj:SetupVFX() end)
end

local function handle_bullet_hit(proj, victim)
    if proj == nil or victim == nil then
        return
    end
    if not is_valid(proj) or not is_valid(victim) then
        return
    end
    if not is_authority(proj) then
        return -- server / host only: it owns the authoritative speed attributes
    end
    if not is_player_character(victim) then
        return -- walls, props, trophies...
    end

    local shooter = nil
    pcall(function()
        shooter = proj.Shooter_UpGunBaseCharacter
    end)
    if shooter == nil or not is_valid(shooter) then
        stats.skipped = stats.skipped + 1
        return
    end
    if victim == shooter then
        return
    end

    local ps = nil
    pcall(function()
        ps = victim.UpGunPlayerState
    end)
    if ps == nil or not is_valid(ps) then
        return
    end

    local dead = false
    pcall(function()
        dead = victim.bIsDead == true
    end)
    if dead then
        return
    end

    apply_chill(victim, ps)
end

local function try_install_hooks()
    if hooks_installed then
        return
    end
    hook_attempts = hook_attempts + 1

    local sample = FindFirstOf(PROJECTILE_CLASS)
    if sample == nil or not is_valid(sample) then
        if hook_attempts == 1 or hook_attempts % 200 == 0 then
            log("Waiting for " .. PROJECTILE_CLASS .. " to load (attempt " .. hook_attempts .. ")")
        end
        return
    end

    local class = sample:GetClass()
    if class == nil or not is_valid(class) then
        return
    end
    local full = class:GetFullName()
    local class_path = full:match("^BlueprintGeneratedClass%s+(.+)$") or full
    hooks_installed = true -- only try once the class exists
    log("Found projectile class: " .. full)

    -- 1) ComponentHit bound event: (HitComponent, OtherActor, OtherComp, NormalImpulse, Hit)
    local hit_ok, hit_pre = pcall(RegisterHook, class_path .. ":" .. HIT_EVENT_FN, function(self_param, hit_component, other_actor_param)
        local ok, err = pcall(function()
            handle_bullet_hit(unwrap(self_param), unwrap(other_actor_param))
        end)
        if not ok then
            stats.errors = stats.errors + 1
            log("hit hook error: " .. tostring(err))
        end
    end)
    if hit_ok and hit_pre ~= nil then
        log("Hooked bullet hit event (" .. HIT_EVENT_FN .. ")")
    else
        log("Could not hook bullet hit event: " .. tostring(hit_pre))
    end

    -- 2) Projectile bounce event as a backup hit source: (ImpactResult, ImpactVelocity)
    local bounce_ok, bounce_pre = pcall(RegisterHook, class_path .. ":" .. BOUNCE_EVENT_FN, function(self_param, impact_result_param)
        local ok, err = pcall(function()
            local hit = unwrap(impact_result_param)
            if hit == nil then
                return
            end
            local actor = nil
            pcall(function()
                actor = hit.Actor
            end)
            if actor ~= nil then
                handle_bullet_hit(unwrap(self_param), actor)
            end
        end)
        if not ok then
            stats.errors = stats.errors + 1
            log("bounce hook error: " .. tostring(err))
        end
    end)
    if bounce_ok and bounce_pre ~= nil then
        log("Hooked bullet bounce event (" .. BOUNCE_EVENT_FN .. ")")
    else
        log("Could not hook bullet bounce event: " .. tostring(bounce_pre))
    end

    -- 3) ReceiveBeginPlay (post): ice-blue bullet tint, purely cosmetic.
    local begin_ok, _, begin_post = pcall(RegisterHook, class_path .. ":" .. BEGIN_PLAY_FN, function() end, function(self_param)
        pcall(tint_projectile, self_param)
    end)
    if begin_ok and begin_post ~= nil then
        log("Hooked bullet ReceiveBeginPlay (post) for ice tint")
    else
        log("Could not hook ReceiveBeginPlay for tint: " .. tostring(begin_post))
    end
end

--------------------------------------------------------------------------------
-- Entry point
--------------------------------------------------------------------------------
local function monitored_tick()
    if not hooks_installed then
        try_install_hooks()
    end
    local ok, err = pcall(process_tick)
    if not ok then
        stats.errors = stats.errors + 1
        log("tick error: " .. tostring(err))
    end
end

log(string.format(
    "Loaded. Ice bullets: every rifle hit slows enemies to %d%% speed for %.1fs, refreshing per hit (server-authoritative, tint=%s).",
    math.floor(SLOW_FACTOR * 100 + 0.5), CHILL_SECONDS, tostring(TINT_BULLETS)))

LoopAsync(TICK_MS, monitored_tick)
try_install_hooks()

-- Test hook only (never set in-game): lets the offline test harness exercise the helpers.
if ICEBULLETS_TEST then
    return {
        set_speed_attribute = set_speed_attribute,
        snapshot_and_slow = snapshot_and_slow,
        write_entry_speeds = write_entry_speeds,
        apply_chill = apply_chill,
        restore_entry = restore_entry,
        process_tick = process_tick,
        tint_projectile = tint_projectile,
        handle_bullet_hit = handle_bullet_hit,
        chilled = chilled,
        stats = stats,
        CHILL_TICKS = CHILL_TICKS,
        SLOW_FACTOR = SLOW_FACTOR,
        MIN_SPEED = MIN_SPEED,
        advance_tick = function() process_tick() end,
        get_tick = function() return tick_count end,
    }
end
