# Scripting

Lua files in `<game>/mods/<name>/scripts/` are loaded at boot and reloaded
within half a second of being saved.

Everything a script can do is a call into one C table, `runtime/hle/acx_api.h`.
A native plugin receives the same table, so neither surface can drift ahead of
the other.

## Memory

Every function takes an address **or a symbol name**.

| | |
|---|---|
| `acx.r8/r16/r32(a)` | unsigned read |
| `acx.rs8/rs16/rs32(a)` | signed read |
| `acx.rf32(a)` | float read |
| `acx.w8/w16/w32(a, v)`, `acx.wf32(a, v)` | write |
| `acx.rstr(a [, max])` | NUL-terminated string |
| `acx.rbytes(a, n)` | `n` bytes as a Lua string |
| `acx.wbytes(a, s)` | a Lua string into guest memory |
| `acx.memset(a, byte, n)` | fill |

## Guest memory of your own

The mod heap is 96 MB above the console's RAM, addressable because the runtime's
flat window covers it. First fit with coalescing, shared with the asset loader.

| | |
|---|---|
| `acx.alloc(n)` / `acx.calloc(n)` | a guest address, 64-byte aligned |
| `acx.free(a)` | release it |
| `acx.cstr(s)` | a Lua string copied into guest memory, NUL-terminated |
| `acx.heap()` | `{ used, free, blocks, base }` |

`acx.cstr` is what makes `acx.call` usable, because the engine looks names up
out of guest memory and a Lua string is not there:

```lua
local name = acx.cstr("PL_PARAM.PRM")
local rows = acx.r32(acx.call("Res_GetByName", name))   -- 42
```

## Symbols

```lua
local s = acx.sym("Res_GetByName")
-- s.addr, s.size, s.kind ("func"|"var"), s.hook, s.recompiled
```

655 named symbols, generated from the IDA database by `acxsdk.py`. Prefer names
over addresses: a name survives the symbol database being regenerated or
retargeted at another dump. An unknown name raises rather than returning zero,
since a silent zero becomes a write to guest address 0.

```
python acxsdk.py find <pattern>
python acxsdk.py hooks --kind indirect --named
```

## Calling the game

```lua
local v0 = acx.call("Res_GetByName", name_ptr)   -- up to eight argument words
```

Four go in registers and the rest on the stack, where o32 puts them.

`acx.invoke` is the whole-register form, for float arguments, a float return, or
reading back more than `v0`:

```lua
local v0, f0 = acx.invoke("SomeFunc",
                          { a0 = obj, f12 = 1.5, stack = { 7, 8 } },
                          { "v0", "f0" })
```

It is register-shaped because o32 puts float arguments in `f12` upward and the
fifth word onward on the stack, and the engine has functions that do both. An
argument list would have to model each convention.

## Hooks

```lua
local h = acx.hook("Res_GetByName", function(ctx)
  ctx.a0 = somewhere_else          -- the original runs with this
  -- return nothing to let it run (the usual case)
  -- return false to suppress it
end)
acx.unhook(h)
```

Any of the 5292 recompiled functions. 256 distinct addresses across all mods,
each with as many handlers as it likes.

`ctx` is the live machine, not a copy. Reading `ctx.a0` reads the register;
writing it writes the register.

| | |
|---|---|
| `ctx.zero ctx.at ctx.v0 ctx.v1 ctx.a0..a3 ctx.t0..t9 ctx.s0..s7 ctx.k0 ctx.k1 ctx.gp ctx.sp ctx.fp ctx.ra` | every GPR, by o32 name |
| `ctx.f0` … `ctx.f31` | every FPR, as a Lua number |
| `ctx.hi`, `ctx.lo` | the multiply/divide pair |
| `ctx:reg(n [, v])` | a GPR by number |
| `ctx:vfpu(n [, v])`, `ctx:vfpuf(n [, v])` | the 128 VFPU words, as bits or as a float |
| `ctx.addr` | the function that was hooked |
| `ctx.when` | `"before"` or `"after"` |
| `ctx.arg0..arg3`, `ctx.farg0..farg7` | the values at entry |
| `ctx:skip()` | same as returning `false` |

The float registers matter: every function in the flight model takes its
arguments in `f12` upward, so an API limited to `a0..a3` could not reach any of
them.

`ctx.arg0..arg3` exist because argument registers are not preserved across a
call, so an after-handler reading `ctx.a0` sees whatever the function left
behind. The snapshot is taken at entry, before any before-handler runs, so it
still names what the caller asked for even when a hook has rewritten the
register.

### Chaining

Two mods hooking the same function both run, in load order, and the original
runs once between the before-handlers and the after-handlers. The first mod to
hook an address captures the original; later ones append.

If any before-handler returns `false` the original is suppressed for the whole
chain, so returning `false` is a decision about every mod hooking that address.

`acx.hook_after(name, fn)` runs after the original, which is what you want when
you need a result rather than an argument. `ctx.v0` is the return value and is
writable.

`acx.unhook(handle)` removes one handler and is safe to call from inside the
handler, which is how a one-shot is written. `acx.moddable()` reports whether
direct calls honour hooks in this build.

### The rule that matters

Let the original run, then adjust. Reimplementing engine logic is how a mod
stops working the next time the engine does something the mod did not model.
`runtime/hle/qol_input.c` in the recompilation repo is the reference.

### Identifying the caller

Several engine functions are called from places that mean different things, and
the argument alone does not distinguish them. `ctx.ra` does.

The clearest case is menu text. MMES row `351 + aircraft` is the aircraft's long
name, and row `384 + weapon` is the weapon's name, so aircraft 42 and weapon 9
are both row 393. A redirect keyed on the row number cannot tell the hangar's
request from the weapons panel's. Keyed on `ctx.ra` it can:

```lua
local LONG_SITE = { [0x0881F0AC] = true }

acx.hook("Menu_ItemSetLabel", function(ctx)
  if LONG_SITE[ctx.ra] and ctx.arg1 == 351 + slot then
    ctx.a1 = my_row
  end
end)
```

## Events

```lua
acx.on("frame",    function(n) end)                  -- once a vblank
acx.on("register", function(name, class, addr) end)  -- an asset registered
acx.ready(function() end)                            -- once, after every
                                                     -- script has loaded
```

Handlers accumulate, so several mods can each take one.

`acx.ready` exists because scripts load in a single alphabetical pass:
`alpha.lua` runs before `beta.lua` and cannot see anything `beta.lua` publishes
to `acx.shared`. Anything that depends on another script goes inside
`acx.ready`.

## Logging

`acx.log(...)` prints to the console with a `[lua]` prefix. It concatenates its
arguments rather than formatting them, so use `string.format` for anything with
placeholders.

## Menu actions

Menus are data: a button with `opens_window = N` opens window N, and a whole
menu tree can be built in `acxfmt.py` without code. What data cannot do is a
*leaf* button, because the engine dispatches those by `(window id, item index)`
in code that has never heard of a new window.

`examples/loudmouth` ships the layer that fixes that. `menu.lua` hooks
`Menu_WindowHandler` and watches for the `0x7000000` flag bits the engine sets
when X is pressed on a leaf; sound, highlight, cursor motion and input lockout
stay the engine's.
