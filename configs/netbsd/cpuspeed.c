#include <sys/param.h>
#include <sys/envsys.h>
#include <sys/sched.h>
#include <sys/sysctl.h>

#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <paths.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <syslog.h>
#include <unistd.h>
#include <util.h>

#include <prop/proplib.h>

#define SENSOR		"rktsadc0"
#define LIMIT		"/var/run/cpuspeed.cap"
#define TOP		2208	/* 2400 is no faster on this chip */
#define SAFE		1608
#define HOT		78
#define COOL		70
#define TOO_HOT		88
#define MAXCPU		32
#define MAXSPEED	16

struct group {
	int first, last, level;
};

static struct group group[MAXCPU];
static int ngroup, nspeed, speed[MAXSPEED];
static volatile sig_atomic_t done;

static void
stop(int sig)
{
	done = 1;
}

static int
set_target(int cpu, int mhz)
{
	char name[64];

	snprintf(name, sizeof(name), "machdep.cpufreq.cpu%d.target", cpu);
	return sysctlbyname(name, NULL, NULL, &mhz, sizeof(mhz));
}

static int
get_available(int cpu, char *buf, size_t len)
{
	char name[64];

	snprintf(name, sizeof(name), "machdep.cpufreq.cpu%d.available", cpu);
	return sysctlbyname(name, buf, &len, NULL, 0);
}

/* Hottest sensor in degrees C, or -1 */
static int
temperature(int fd)
{
	prop_dictionary_t all, d;
	prop_array_t sensors;
	prop_object_iterator_t it;
	prop_object_t o;
	int64_t v, max = -1;

	if (prop_dictionary_recv_ioctl(fd, ENVSYS_GETDICTIONARY, &all) != 0)
		return -1;
	sensors = prop_dictionary_get(all, SENSOR);
	if (sensors != NULL && (it = prop_array_iterator(sensors)) != NULL) {
		while ((d = prop_object_iterator_next(it)) != NULL) {
			o = prop_dictionary_get(d, "state");
			if (o == NULL || !prop_string_equals_string(o, "valid"))
				continue;
			o = prop_dictionary_get(d, "cur-value");
			if (o == NULL)
				continue;
			v = prop_number_signed_value(o);
			if (v > max)
				max = v;
		}
		prop_object_iterator_release(it);
	}
	prop_object_release(all);
	return max < 0 ? -1 : (int)((max - 273150000) / 1000000);
}

static void
set_level(struct group *g, int level)
{
	if (g->level == level)
		return;
	if (set_target(g->first, speed[level]) == 0)
		g->level = level;
	else if (errno != EBUSY)
		syslog(LOG_ERR, "cpu%d: %d MHz: %m", g->first, speed[level]);
}

static int
level_for(int mhz)
{
	int i;

	for (i = nspeed - 1; i > 0; i--)
		if (speed[i] <= mhz)
			break;
	return i;
}

static void
report(int limit, int top)
{
	FILE *f;

	if ((f = fopen(LIMIT ".new", "w")) == NULL)
		return;
	fprintf(f, "%d %d\n", limit, top);
	if (fclose(f) == 0)
		rename(LIMIT ".new", LIMIT);
}

static int
by_speed(const void *a, const void *b)
{
	return *(const int *)a - *(const int *)b;
}

int
main(void)
{
	uint64_t now[MAXCPU][CPUSTATES], old[MAXCPU][CPUSTATES];
	char buf[256], *p, *s;
	int ncpu, fd, i, c, t, cap, reported = -1, hold = 0, noread = 0;
	size_t len = sizeof(ncpu);

	if (sysctlbyname("hw.ncpu", &ncpu, &len, NULL, 0) != 0 ||
	    ncpu > MAXCPU)
		errx(1, "cannot count the CPUs");
	for (c = 0; c < ncpu; c++) {
		if (get_available(c, buf, sizeof(buf)) != 0) {
			if (ngroup > 0)
				group[ngroup - 1].last = c;
			continue;
		}
		group[ngroup++] = (struct group){ c, c, -1 };
		if (nspeed > 0)
			continue;
		for (s = buf; (p = strsep(&s, " ")) != NULL; )
			if (atoi(p) > 0 && atoi(p) <= TOP && nspeed < MAXSPEED)
				speed[nspeed++] = atoi(p);
	}
	if (ngroup == 0 || nspeed == 0)
		errx(1, "no CPU speed control");
	qsort(speed, nspeed, sizeof(speed[0]), by_speed);

	if ((fd = open(_PATH_SYSMON, O_RDONLY)) < 0)
		err(1, "%s", _PATH_SYSMON);
	if (temperature(fd) < 0)
		errx(1, "no temperature from " SENSOR);

	if (daemon(0, 0) != 0)
		err(1, "daemon");
	pidfile(NULL);
	openlog("cpuspeed", LOG_PID, LOG_DAEMON);
	signal(SIGTERM, stop);
	signal(SIGINT, stop);

	cap = nspeed - 1;
	memset(old, 0, sizeof(old));
	while (!done) {
		t = temperature(fd);
		if (t < 0) {
			if (noread++ == 0)
				syslog(LOG_WARNING, "no temperature reading");
			cap = MIN(cap, level_for(SAFE));
		} else {
			noread = 0;
			if (t >= TOO_HOT)
				cap = 0;
			else if (t >= HOT && cap > 0)
				cap--;
			else if (t <= COOL && cap < nspeed - 1 && hold == 0)
				cap++;
			if (t >= HOT)
				hold = 10;
			else if (hold > 0)
				hold--;
		}

		if (cap != reported) {
			report(speed[cap], speed[nspeed - 1]);
			reported = cap;
		}

		len = ncpu * sizeof(now[0]);
		if (sysctlbyname("kern.cp_time", now, &len, NULL, 0) != 0) {
			syslog(LOG_ERR, "kern.cp_time: %m");
			break;
		}
		for (i = 0; i < ngroup; i++) {
			struct group *g = &group[i];
			int busy = 0, want;

			for (c = g->first; c <= g->last; c++) {
				uint64_t total = 0, idle;

				for (int n = 0; n < CPUSTATES; n++)
					total += now[c][n] - old[c][n];
				idle = now[c][CP_IDLE] - old[c][CP_IDLE];
				if (total > 0)
					busy = MAX(busy,
					    (int)(100 * (total - idle) / total));
			}
			if (busy >= 50)
				want = nspeed - 1;
			else if (busy < 25)
				want = MAX(g->level - 1, 0);
			else
				want = MAX(g->level, 0);
			set_level(g, MIN(want, cap));
		}
		memcpy(old, now, sizeof(old));
		usleep(500000);
	}

	for (i = 0; i < ngroup; i++)
		set_level(&group[i], level_for(SAFE));
	unlink(LIMIT);
	return 0;
}
