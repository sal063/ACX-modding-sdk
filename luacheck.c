/* luacheck.c -- does the generated Lua parse?
 *
 * `acxplane.py` writes scripts, and a script that does not parse is a mod that
 * silently does nothing: the runtime reports the error to the console and
 * carries on, so the only symptom is that the aircraft you added is not there.
 * The selftest wants to catch that, and the only authority on Lua syntax is
 * Lua -- so this links the interpreter the runtime itself bundles and asks it
 * to load each file without running it.
 *
 *   gcc -O1 -w -I../Ace-Combat-X-Recompilation/third_party/lua \
 *       -o ../Ace-Combat-X-Recompilation/build/luacheck.exe luacheck.c \
 *       ../Ace-Combat-X-Recompilation/third_party/lua/l*.c
 *
 * (that glob picks up lua.c and luac.c too if they are present -- exclude
 * them, they have their own main). The selftest looks for the result in
 * build/, then on PATH, then at $ACX_LUAC, and skips the gate if none of the
 * three is there.
 */
#include <stdio.h>
#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"

int main(int argc, char **argv)
{
    int bad = 0, i;
    for (i = 1; i < argc; i++) {
        lua_State *L = luaL_newstate();
        luaL_openlibs(L);
        if (luaL_loadfile(L, argv[i]) != LUA_OK) {
            printf("FAIL %s: %s\n", argv[i], lua_tostring(L, -1));
            bad = 1;
        } else {
            printf("ok   %s\n", argv[i]);
        }
        lua_close(L);
    }
    return bad;
}
