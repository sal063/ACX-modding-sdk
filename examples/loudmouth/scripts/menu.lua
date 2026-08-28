-- menu.lua -- make menu buttons do things.
--
-- The navigation graph is already pure data: a WND_ITEM row with
-- opens_window = N opens window N, and you can build a whole menu tree with
-- acxfmt without a line of code.  Opening a window is NOT an action and does
-- not belong here.
--
-- What data cannot do is a LEAF button -- one with opens_window = -1 --
-- because the game dispatches those by (window id, item index) in code that
-- has never heard of your window.  This closes that gap, in Lua.
--
-- WHERE IT ATTACHES
-- Menu_WindowHandler is object class 100's message handler.  Every menu in
-- the game arrives through the handler pointer at obj+12, so it has zero code
-- cross-references and is hookable even in a build without --moddable.
--
-- HOW A PRESS IS DETECTED
-- Menu_LiveInput sets `flags |= 0x7000000` at window+16 when X is pressed on
-- a leaf, and holds input for six frames.  Watching the rising edge of those
-- bits is the whole trick.  The engine's own sound, highlight, cursor motion
-- and input lockout all still happen; nothing here reimplements any of it.
-- A button that opens a window never sets those bits, so listing one has no
-- effect.
--
-- This runs on acx.hook_after, because the bits do not exist until the
-- engine has processed input.  "Let the original run and then adjust" is the
-- rule for every hook in this project.

local M = { actions = {}, clamps = {}, log = true }

local WIN      = 224          -- the window struct inside the object
local W_ID     = 0            -- s16  window id
local W_ITEMS  = 8            -- u32  pointer to this window's first WND_ITEM
local W_FLAGS  = 16           -- u32
local W_COUNT  = 46           -- s8   item count
local W_STATE  = 47           -- u8   3 = live
local W_CURSOR = 48           -- s8   highlighted item
local PRESSED  = 0x7000000
local MSG_UPDATE = 1

local cfg = acx.sym("g_Config").addr

-- ---------------------------------------------------------------- API

--- Run fn(win, item) when a leaf button is pressed.
--  `id` is a window id, or "*" for any window.
function M.on(id, item, fn) M.actions[id .. "." .. item] = fn end

--- Hide items past `n` from the game's own cursor read-back.
--  Several screens call Menu_GetCursor(cfg, windowId) after their window
--  closes and use the result as an index into a table sized to the SHIPPED
--  item count -- window 6's help line copies six rows onto the stack -- so a
--  seventh button would make them read past it.  This holds the config byte
--  at n-1 while the extra button is highlighted: the game's own code sees the
--  cursor resting on the last shipped item, this layer sees the truth.
function M.clamp(id, n) M.clamps[id] = n end

--- The three bytes that decide which mission loads.
function M.mission(area, id, diff)
  acx.w8(cfg + 327, area)
  acx.w8(cfg + 328, id)
  if diff then acx.w8(cfg + 329, diff) end
end

function M.difficulty(d) acx.w8(cfg + 329, d) end
function M.mode(m)       acx.w8(cfg + 320, m) end
function M.close(win)    acx.call("Menu_CloseWindow", win.obj) end

-- ---------------------------------------------------------------- guts

local seen = {}          -- obj -> were the pressed bits already set last time?

local function window_of(obj)
  local w = obj + WIN
  return {
    obj    = obj,
    w      = w,
    id     = acx.rs16(w + W_ID),
    items  = acx.r32(w + W_ITEMS),
    flags  = acx.r32(w + W_FLAGS),
    count  = acx.rs8(w + W_COUNT),
    state  = acx.r8(w + W_STATE),
    cursor = acx.rs8(w + W_CURSOR),
  }
end

--- WND_ITEM +2 is opens_window; -1 means nothing opens, so it is a leaf.
local function is_leaf(win, i)
  if win.items == 0 or i < 0 or i >= win.count then return false end
  return acx.rs16(win.items + 20 * i + 2) == -1
end

acx.hook_after("Menu_WindowHandler", function(ctx)
  -- The message is the low byte: Menu_WindowHandler takes it as an
  -- unsigned char, so callers may leave rubbish in the rest of the register.
  if (ctx.a1 & 0xFF) ~= MSG_UPDATE then return end
  local win = window_of(ctx.a0)
  if win.id < 0 or win.id > 255 then return end

  -- The clamp goes here rather than on a timer, because Menu_LiveInput has
  -- just written the cursor through Menu_SetCursor and this is the first
  -- moment it can be corrected.
  local n = M.clamps[win.id]
  if n and win.cursor >= n then acx.w8(cfg + win.id, n - 1) end

  local now = (win.flags & PRESSED) == PRESSED
  if now and not seen[win.obj] then
    seen[win.obj] = true
    if is_leaf(win, win.cursor) then
      local fn = M.actions[win.id .. "." .. win.cursor]
              or M.actions["*." .. win.cursor]
      if M.log then
        acx.log(string.format("menu: window %d item %d pressed%s",
                              win.id, win.cursor, fn and "" or " (no action)"))
      end
      if fn then
        local ok, err = pcall(fn, win, win.cursor)
        if not ok then acx.log("menu action failed: " .. tostring(err)) end
      end
    end
  elseif not now then
    seen[win.obj] = nil
  end
end)

acx.shared.menu = M
acx.log("menu action layer installed (hook_after on Menu_WindowHandler)")
return M
