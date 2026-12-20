/* Native macOS launcher embedding libpython so TCC/Login Items identify Orbis. */
#include <Python.h>
#include <mach-o/dyld.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <libgen.h>

static int has_py_suffix(const char *s) {
    if (!s) return 0;
    size_t len = strlen(s);
    return len >= 3 && strcmp(s + len - 3, ".py") == 0;
}

static int read_default_script(char *out, size_t out_size) {
    uint32_t exe_size = PATH_MAX;
    char exe_buf[PATH_MAX];
    if (_NSGetExecutablePath(exe_buf, &exe_size) != 0) {
        return 0;
    }

    char resolved[PATH_MAX];
    if (!realpath(exe_buf, resolved)) {
        strncpy(resolved, exe_buf, sizeof(resolved) - 1);
        resolved[sizeof(resolved) - 1] = '\0';
    }

    char *dir = dirname(resolved);
    if (!dir) return 0;

    char cfg_path[PATH_MAX];
    int n = snprintf(cfg_path, sizeof(cfg_path), "%s/../Resources/bridge_path.txt", dir);
    if (n <= 0 || (size_t)n >= sizeof(cfg_path)) {
        return 0;
    }

    FILE *fp = fopen(cfg_path, "r");
    if (!fp) return 0;

    if (!fgets(out, (int)out_size, fp)) {
        fclose(fp);
        return 0;
    }
    fclose(fp);

    size_t len = strlen(out);
    while (len > 0 && (out[len - 1] == '\n' || out[len - 1] == '\r' || out[len - 1] == ' ' || out[len - 1] == '\t')) {
        out[--len] = '\0';
    }
    return len > 0;
}

int main(int argc, char **argv) {
    if (argc >= 2 && has_py_suffix(argv[1])) {
        return Py_BytesMain(argc, argv);
    }

    char script_buf[PATH_MAX];
    const char *env_script = getenv("ORBIS_BRIDGE_SCRIPT");
    const char *script_path = NULL;

    if (env_script && env_script[0] != '\0') {
        script_path = env_script;
    } else if (read_default_script(script_buf, sizeof(script_buf))) {
        script_path = script_buf;
    } else {
        fprintf(stderr, "Orbis launcher error: could not locate orbis_bridge.py\n");
        return 2;
    }

    int new_argc = argc + 1;
    char **new_argv = (char **)calloc((size_t)(new_argc + 1), sizeof(char *));
    if (!new_argv) {
        fprintf(stderr, "Orbis launcher error: out of memory\n");
        return 2;
    }

    new_argv[0] = argv[0];
    new_argv[1] = (char *)script_path;
    for (int i = 1; i < argc; i++) {
        new_argv[i + 1] = argv[i];
    }
    new_argv[new_argc] = NULL;

    int rc = Py_BytesMain(new_argc, new_argv);
    free(new_argv);
    return rc;
}
