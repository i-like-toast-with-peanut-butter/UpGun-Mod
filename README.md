# UpGun Mods

Mod repository for **UpGun**, synced automatically by **UpGun Launcher**
(`UpGunLauncher.exe`).

## UpGun Launcher (easy install for friends)

Friends don't need to touch any files: download **`UpGunLauncher.exe`** from the
[latest release](../../releases/latest), run it, and click **Launch Modded**.

The launcher auto-detects UpGun, installs UE4SS if missing, syncs the mods from
this repository (`main` branch) on every start, lets you toggle each mod on/off,
and can launch the game either modded or vanilla. Every mod row shows a scope
badge (**Server (Host)**, **Client**, **Both** or **Unknown**) so players know
who needs it enabled (see [Mod metadata](#mod-metadata-modjson)). It also updates itself: on
startup it compares its version with the newest GitHub Release and, if newer,
downloads `UpGunLauncher.exe`, swaps itself in and restarts (v1.1.0+; click the
version badge to check manually). Its source code lives in [`launcher/`](launcher/).

## Repository layout

Every top-level folder that contains `Scripts/` or `enabled.txt` is one UE4SS
mod (other folders, like `launcher/`, are ignored by the sync). The launcher
downloads this repo's `main` branch and extracts each mod to:

```
<UpGun>\Binaries\Win64\ue4ss\Mods\<ModName>\
```

Existing `mods.txt` toggles are preserved, and newly synced mods are enabled by
default (`<ModName> : 1` plus an `enabled.txt` inside the mod folder).

### Mod metadata (`mod.json`)

Each mod folder declares its **network scope** — who must have the mod enabled
for it to work — in a tiny `mod.json` next to `Scripts/`:

```json
{
  "scope": "server"
}
```

| `scope` value | Launcher badge | Who needs the mod enabled |
|---|---|---|
| `server` (aliases: `host`, `host/server`, `server (host)`) | **Server (Host)** — amber | Only the custom-lobby host. The mod runs host/server-side logic; joining players don't need it. |
| `client` | **Client** — blue | Every player who joins, locally (HUD, input, visuals, client-side logic). |
| `both` (aliases: `everyone`, `all`) | **Both** — green | The host and every joining player. |
| omitted / unknown | **Unknown** — grey | Fallback for mods without (valid) metadata. |

- Values are case-insensitive; anything unrecognised falls back to `Unknown`.
- **Fallback without `mod.json`:** the launcher also reads a `-- @scope <value>`
  comment within the first 40 lines of `Scripts/main.lua`, e.g.
  `-- @scope server`.
- The launcher parses this during discovery/sync, shows the badge next to each
  mod's name in its MODS list, and includes it in sync log lines
  (`Installed new mod 'X' [Server (Host)] and enabled it ...`).

## Mods

### InfiniteRounds

**Scope: Server (Host)** — only the custom-lobby host needs this mod enabled
(`mod.json`: `{"scope": "server"}`). Raises the custom-lobby round limit so
matches no longer stop at the stock maximum.

- **Why Server (Host) only:** the round-limit check
  (`AUpGunDeathmatchGameMode::IsOutOfRounds()`) and the `RoundCount` setting
  live on the host's listen server, and the rounds-counter widget is widened on
  the host's own lobby UI. Joining players don't run that logic and don't need
  the mod — once the host picks a value it replicates with the lobby/match
  settings (`RoundCount` is a replicated property), so 30/40/255-round lobbies
  work for vanilla clients too.
- **What it changes:** the round ("score") limit of a custom lobby is the
  `RoundCount` field of the lobby's `AUpGunDeathmatchSettings` actor (used by
  both Deathmatch and GunGame). The game ends a match when
  `AUpGunDeathmatchGameMode::IsOutOfRounds()` sees
  `GameState.Round >= Settings.RoundCount`.
- **What the mod does:** clamps `RoundCount` to `1..255` (it never forces a
  specific value, so you can pick e.g. 15, 30, 40 or 255 rounds) and raises the
  lobby's rounds counter widget to allow the full `1..255` range. The stock
  counter UI only lets you select small values, which is why 30+ rounds are not
  reachable without the mod.
- **Why 255 is the maximum:** `RoundCount` is a `uint8`; `0` would end the
  match immediately (`Round 0 >= 0`), so the highest usable limit is `255`.
- **Install manually:** copy `InfiniteRounds` into
  `<UpGun>\Binaries\Win64\ue4ss\Mods\` and add `InfiniteRounds : 1` to
  `ue4ss\Mods\mods.txt` (or just use the launcher).

### IceBullets

**Scope: Server (Host)** — only the custom-lobby host needs it enabled
(`mod.json`: `{"scope": "server"}`). The ice counterpart of fire bullets: every
rifle bullet that hits an enemy chills them instead of burning them.

- **Effect:** a rifle hit slows the victim to **55% movement speed for 2.5 s**.
  Every further hit refreshes the timer, so sustained fire keeps them slowed.
  Walk/crouch speed attributes (`WalkSpeed`, `CrouchSpeed`) and the character's
  `CharacterMovement` limits are slowed through the replicated GAS attributes,
  so the victim moves slower on every machine even without the mod. Values are
  restored **exactly** when the chill expires or the victim dies.
- **Blue bullets:** clients tint rifle bullets ice-blue (`OverrideColor` /
  `BulletColor`); cosmetic only and visible on every machine running the mod
  (UpGun Launcher installs it for everyone).
- **How it works:** hooks `BP_Weapon_RifleProjectile_C`'s ComponentHit event and
  its projectile-bounce backup, reads `Shooter_UpGunBaseCharacter`, ignores
  walls/props, self-hits and non-authority copies, and applies the slow only on
  the host. A 100 ms tick handles expiry and restores the original speeds.
  Failures are logged as `[IceBullets]` in `ue4ss\UE4SS.log` and never break
  normal bullet hits. Details are in the header comment of `Scripts/main.lua`.
- **Tuning:** `SLOW_FACTOR` (0.55), `CHILL_SECONDS` (2.5), `MIN_SPEED` (50) and
  `TINT_BULLETS` at the top of `Scripts/main.lua`.
- **Global for now:** every player's rifle bullets chill. Toggle `IceBullets`
  off in UpGun Launcher (or `IceBullets : 0` in `mods.txt`) to disable it.

## Manual install (any mod)

1. Copy the mod folder into
   `C:\Program Files (x86)\Steam\steamapps\common\UpGun\UpGun\Binaries\Win64\ue4ss\Mods\`.
2. Add `<ModName> : 1` to `ue4ss\Mods\mods.txt` (or create an empty `enabled.txt`
   inside the mod folder).
3. Make sure UE4SS itself is installed (`dwmapi.dll` and the `ue4ss` folder in
   `Binaries\Win64`).
