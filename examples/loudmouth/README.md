# loudmouth

A Lua mod. No binary assets, nothing generated — copy the folder into
`game/mods/` and run `pspreco-sdl3.exe`.

```
game/mods/loudmouth/scripts/menu.lua        the action layer
game/mods/loudmouth/scripts/loudmouth.lua   your part
```

Press buttons. Watch the console.

## What menu.lua is for

Menu navigation is already data: a `WND_ITEM` row with `opens_window = N`
opens window N, and you can build a whole menu tree in `acxfmt` without
writing code. What data *can't* do is a leaf button — one that opens nothing —
because the game dispatches those by `(window id, item index)` in code that
has never heard of your window.

`menu.lua` closes that. It hooks `Menu_WindowHandler` and watches for the
`0x7000000` bits that the engine sets when you press X on a leaf. Everything
else — the click sound, the highlight, the six-frame input lockout — is still
the engine's. Nothing is reimplemented.

## The commented-out poke

There's a `CREDITS` line in `loudmouth.lua` pointing at `cfg+0x140` and the
write is commented out. That offset is a **guess**. The pattern is the point:
log the value first, confirm it's the number you expect, *then* uncomment the
write. Poking an address you haven't verified is how you corrupt a save and
spend an evening working out why.

If you find the real offset, the fix is one line and you should tell someone.

## Hot reload

Save the file. It reloads within half a second, and the handlers you
registered are replaced rather than added twice. You can rewrite an action
mid-mission.
