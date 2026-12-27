#include "TerminalPTY.h"
#include <fcntl.h>
#include <signal.h>
#include <sys/ioctl.h>
#include <unistd.h>
#include <util.h>

// Only async-signal-safe operations between forkpty and exec in the GUI process.
pid_t wwi_start(int *fd, const char *cwd, char **args, char **env, int cols, int rows) {
    struct winsize size = {.ws_col = cols, .ws_row = rows};
    pid_t pid = forkpty(fd, NULL, NULL, &size);
    if (pid == 0) {
        sigset_t empty;
        sigemptyset(&empty);
        sigprocmask(SIG_SETMASK, &empty, NULL);
        for (int i = 1; i < NSIG; ++i) signal(i, SIG_DFL);
        if (chdir(cwd) == 0) execve(args[0], args, env);
        const char msg[] = "Cannot start shell in the selected folder.\r\n";
        write(2, msg, sizeof(msg) - 1);
        _exit(127);
    }
    if (pid > 0) {
        fcntl(*fd, F_SETFD, FD_CLOEXEC);
        fcntl(*fd, F_SETFL, O_NONBLOCK);
    }
    return pid;
}

void wwi_resize(int fd, int cols, int rows) {
    struct winsize size = {.ws_col = cols, .ws_row = rows};
    ioctl(fd, TIOCSWINSZ, &size);
}

void wwi_hangup(int fd) {
    pid_t fg = tcgetpgrp(fd);
    if (fg > 1 && fg != getpgrp()) kill(-fg, SIGHUP);
}
