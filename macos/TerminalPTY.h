#include <sys/types.h>
pid_t wwi_start(int *fd, const char *cwd, char **args, char **env, int cols, int rows);
void wwi_resize(int fd, int cols, int rows);
void wwi_hangup(int fd);
