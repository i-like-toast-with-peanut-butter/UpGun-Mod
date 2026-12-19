# UpGun Mods

Mod repository for **UpGun**, synced automatically by **UpGun Launcher**
(`UpGunLauncher.exe`).

## UpGun Launcher (easy install for friends)

Friends don't need to touch any files: download **`UpGunLauncher.exe`** from the
[latest release](../../releases/latest), run it, and click **Launch Modded**.

The launcher auto-detects UpGun, installs UE4SS if missing, syncs the mods from
this repository (`main` branch) on every start, lets you toggle each mod on/off,
and can launch the game either modded or vanilla. It also updates itself: on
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

## Mods

### InfiniteRounds

Raises the custom-lobby round limit so matches no longer stop at the stock
maximum.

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

## Manual install (any mod)

1. Copy the mod folder into
   `C:\Program Files (x86)\Steam\steamapps\common\UpGun\UpGun\Binaries\Win64\ue4ss\Mods\`.
2. Add `<ModName> : 1` to `ue4ss\Mods\mods.txt` (or create an empty `enabled.txt`
   inside the mod folder).
3. Make sure UE4SS itself is installed (`dwmapi.dll` and the `ue4ss` folder in
   `Binaries\Win64`).
