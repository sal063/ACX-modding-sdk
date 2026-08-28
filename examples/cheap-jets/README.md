# cheap-jets

Every aircraft in the hangar costs 1 credit.

```
python make.py ../../../Ace-Combat-X-Recompilation/game
```

Then run the game and look at the hangar. That's it.

## Why it's a recipe and not a file

`PL_PARAM.PRM` is 16,476 bytes of Namco's data with four bytes changed per
row. Shipping it would be shipping the game's aircraft table, so the mod is
the script that makes it from *your* copy. Every binary example here works the
same way.

## The one thing worth knowing

The price is the `u32` at row+372. There is another money-looking field at
+300 and it is *not* the price — it's the mastery target, the number the
`%03d/100%%` proficiency readout divides by. Set that one to 1 by mistake and
you get a plane you can buy normally and master instantly, which is a
confusing bug to chase.

Row 40 and row 41 aren't aircraft. They're the ceiling and floor that the
upgrade-parts pass clamps every field against. Setting their price does
nothing, and this mod sets them anyway because it's simpler to say "all rows"
than to special-case two that don't matter.
