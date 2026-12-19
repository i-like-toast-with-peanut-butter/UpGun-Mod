# UpGun Mods

Mod repository for **UpGun**, synced automatically by **UpGun Launcher**
(`UpGunLauncher.exe`).

## Repository layout

Every top-level folder is one UE4SS mod. The launcher downloads this repo's
`main` branch, treats each folder that contains `Scripts/` or `enabled.txt` as a
mod, and extracts it to:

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
