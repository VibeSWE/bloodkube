// Script the installed CLI from PID 1. No host commands, kubectl executable
// or client network interface are present on this boot.
static FILE *transcript;
static int client_port;

static void cli(int expected, const char *op, const char *arg, const char *second, const char *third) {
    char port[12];
    snprintf(port, sizeof port, "%d", client_port);
    int out[2];
    CHECK(!pipe2(out, O_CLOEXEC));
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (!pid) {
        if (setgroups(0, NULL) || setgid(1001) || setuid(1001) || chdir("/client") ||
            dup2(out[1], 1) != 1 || dup2(out[1], 2) != 2) _exit(126);
        execl(BIN, BIN, "kubectl", "--cluster", "red", "--port", port, op, arg, second,
              third, !strcmp(op, "exec") ? "inspect" : NULL, NULL);
        _exit(127);
    }
    close(out[1]);
    FILE *stream = fdopen(out[0], "r");
    CHECK(stream);
    char result[16384] = {0};
    size_t n = fread(result, 1, sizeof result, stream);
    CHECK(feof(stream) && n && n < sizeof result && result[n-1] == '\n');
    fclose(stream);
    if (expected == 0 && strncmp(result, "{", 1) && strcmp(op, "logs") && strcmp(op, "exec"))
        fprintf(stderr, "unexpected %s %s output %.200s\n", op, arg, result);
    exited(pid, expected);
    CHECK(fprintf(transcript, "CLI %d %d %s %s", pid, expected, op, arg) > 0);
    if (second) fprintf(transcript, " %s", second);
    if (third) fprintf(transcript, " %s", third);
    if (!strcmp(op, "exec")) fputs(" inspect", transcript);
    fputc('\n', transcript);
    for (char *line = strtok(result, "\n"); line; line = strtok(NULL, "\n"))
        fprintf(transcript, "OUT %s\n", line);
}

static void inventory(void) {
    const char *resources[] = {"configmaps", "persistentvolumeclaims", "deployments",
                               "replicasets", "pods", "services", "endpointslices"};
    for (size_t i = 0; i < sizeof resources / sizeof *resources; i++)
        cli(0, "get", resources[i], NULL, NULL);
}

static void client_step(const char *step) {
    if (!transcript) {
        client_barrier(step);
        return;
    }
    phase = step;
    printf("G1 embedded %s\n", step);
    if (!strcmp(step, "deploy")) {
        inventory();
        cli(1, "create", "-f", "deployment.json", NULL);
        cli(0, "create", "-f", "config.json", NULL);
        cli(0, "create", "-f", "claim.json", NULL);
        cli(0, "create", "-f", "service.json", NULL);
        cli(0, "create", "-f", "deployment.json", NULL);
        cli(0, "watch", "pods", "3", "3");
        cli(1, "delete", "persistentvolumeclaims", "data", NULL);
        cli(1, "delete", "configmaps", "settings", NULL);
    } else if (!strcmp(step, "replace")) {
        cli(0, "delete", "pods", "demo-0", NULL);
        cli(0, "watch", "pods", "11", "4");
    } else if (!strcmp(step, "cleanup")) {
        cli(0, "delete", "deployments", "demo", NULL);
        cli(0, "delete", "services", "svc", NULL);
        cli(0, "delete", "persistentvolumeclaims", "data", NULL);
        cli(0, "delete", "configmaps", "settings", NULL);
        inventory();
        return;
    }
    inventory();
    cli(0, "logs", "demo-0", NULL, NULL);
    cli(0, "exec", "demo-0", "--", "/probe");
}

static void client_begin(void) {
    CHECK(!chown("/client", 1001, 1001) && !chmod("/client", 0700));
    CHECK(!chown("/client/admin.key", 1001, 1001));
    CHECK(!chmod("/client/admin.key", 0600));
    transcript = fopen("/transcript", "we");
    CHECK(transcript);
}

static void client_end(void) {
    CHECK(!fclose(transcript));
    FILE *file = fopen("/transcript", "r");
    CHECK(file);
    char line[16384];
    while (fgets(line, sizeof line, file)) fputs(line, stdout);
    CHECK(feof(file) && !fclose(file));
}
