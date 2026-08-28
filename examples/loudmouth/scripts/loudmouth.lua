-- loudmouth.lua -- say something when a menu button is pressed.
--
-- Needs menu.lua alongside it (copy it from examples/loudmouth or from the
-- spike mod).  Drop both in mods/loudmouth/scripts/ and run the moddable
-- build.  Edit and save while the game is running; it reloads.

-- Scripts load alphabetically in one pass, so "loudmouth.lua" runs before
-- "menu.lua" and acx.shared.menu is not there yet.  acx.ready defers until
-- every script has loaded, which is the fix for any cross-file dependency.
acx.ready(function()

local menu = acx.shared.menu
if not menu then
  acx.log("loudmouth: menu.lua is missing -- both files go in scripts/")
  return
end

-- Window 6 is the pre-mission menu: Mission Start / Briefing / Hangar / Save
-- / Load / Options.  Item 0 is Mission Start.
menu.on(6, 0, function()
  acx.log("loudmouth: here we go")
end)

-- "*" matches any window, so this fires for item 0 of everything.  Handy
-- while you are working out which window is which -- the log prints the id.
menu.on("*", 0, function(win, item)
  acx.log(string.format("loudmouth: window %d item %d", win.id, item))
end)

-- Something with an actual effect: give yourself money when you press Options
-- on the mission menu.  The credits live in the config object; this reads and
-- writes it rather than assuming, so it survives being wrong about the offset
-- (you get a log line instead of a corrupted save).
local CREDITS = acx.sym("g_Config").addr + 0x140   -- a guess, see below
menu.on(2, 5, function()
  local before = acx.r32(CREDITS)
  acx.log(string.format("loudmouth: word at cfg+0x140 is %d (0x%X)",
                        before, before))
  -- Uncomment once you have confirmed the offset from the log:
  -- acx.w32(CREDITS, 999999)
end)

acx.log("loudmouth ready")

end)
