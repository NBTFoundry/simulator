/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The instrument cluster (KOMBI) of a car that takes its route guidance over the car's network,
 * a G-series BMW or a Supra: SOME/IP on TCP at 160.48.199.96:30502, service B006. The manager
 * writes there what applications have for the cluster and the head-up display (RPM and gear).
 *
 * Every request is answered. What the driver would read goes to /tmp/sim-kombi (one line, empty:
 * nothing), and each change of it to the output. As a car's, it shows a new guidance only when the
 * one before was ended as iDrive ends its own: the states 7, 5 and 0, the empty list, then the
 * destination; otherwise it goes on answering, and shows nothing any more.
 *
 * The manager writes only while the car's own navigation guides nobody, which it reads as car data
 * through iDrive. There is no navigation computer here to say so, so this says it in iDrive's
 * place, whenever the manager asks: at once, for the manager takes its text back meanwhile.
 *
 * A file sim-kombi.again beside the text switches the cluster off and on.
 */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

enum { PORT = 30502, SERVICE = 0xb006, HEADER = 16, BODY = 1400, LINKS = 4, TEXT = 200 };
enum { ROAD = 3, INSTANCE = 9, LIST = 12, M_ROAD = 3, M_DESTINATION = 17, M_LIST = 32, M_STATE = 33 };
enum { RUNS = 1, SHOWS = 2 };

static struct { int state, ending, listed, dead; char road[TEXT], shown[TEXT]; } Cluster;
static struct { int fd; uint32_t have; uint8_t in[HEADER + BODY]; } Links[LINKS];

static uint32_t word(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
static unsigned half(const uint8_t *p) { return (unsigned)p[0] << 8 | p[1]; }

static void say(const char *what, const char *text) {
    struct timeval now;
    struct tm tm;
    time_t s;
    gettimeofday(&now, NULL);
    s = now.tv_sec;
    gmtime_r(&s, &tm);  /* the guest's clock holds local time */
    printf("%02d:%02d:%02d.%03d %s%s\n", tm.tm_hour, tm.tm_min, tm.tm_sec, (int)(now.tv_usec / 1000), what, text);
    fflush(stdout);
}

static const char *Folder = "/tmp";

static void show(void) {
    char now[200], new[200];
    const char *text = Cluster.state == SHOWS && Cluster.listed && !Cluster.dead ? Cluster.road : "";
    FILE *f;
    if (!strcmp(text, Cluster.shown)) return;
    snprintf(Cluster.shown, sizeof Cluster.shown, "%s", text);
    say(*text ? "shows: " : "shows nothing", text);
    snprintf(now, sizeof now, "%s/sim-kombi", Folder);
    snprintf(new, sizeof new, "%s/sim-kombi.new", Folder);
    if ((f = fopen(new, "w")) != NULL) {
        fprintf(f, "%s\n", text);
        fclose(f);
        rename(new, now);
    }
}

/* A text: its length, the byte order mark, UTF-16 up to a zero. */
static void read_text(const uint8_t *p, uint32_t n, char *out, size_t size) {
    uint32_t i;
    size_t at = 0;
    for (i = 6; i + 1 < n && at + 1 < size; i += 2) {
        unsigned c = half(p + i);
        if (!c) break;
        out[at++] = c < 128 ? (char)c : '?';
    }
    out[at] = 0;
}

/* Of a guidance's end, step by step: 7, 5, 0, the empty list (4), the destination (5: ended). */
static void ends(int step) {
    Cluster.ending = Cluster.ending == step - 1 ? step : step == 1 ? 1 : Cluster.ending == 5 ? 5 : 0;
}

static void begins(void) {
    if (Cluster.ending != 5 && !Cluster.dead) {
        Cluster.dead = 1;
        say("a guidance begins before the last one was ended whole: nothing is shown any more", "");
    }
    Cluster.ending = 0;
    Cluster.road[0] = 0;
}

/* A request's body: 4 bytes, then the kind of record (a byte), 13 more, its fields from 22 on. */
static void request(unsigned method, const uint8_t *b, uint32_t n) {
    unsigned kind = n > 4 ? b[4] : 0;
    if (method == ROAD && kind == M_ROAD && n > 28) {
        read_text(b + 24, n - 24, Cluster.road, sizeof Cluster.road);
    } else if (method == LIST && kind == M_LIST && n > 26) {
        Cluster.listed = word(b + 22) != 0;
        if (!Cluster.listed) ends(4);
    } else if (method == INSTANCE && kind == M_DESTINATION) {
        if (Cluster.ending == 4) ends(5);
    } else if (method == INSTANCE && kind == M_STATE && n > 30) {
        int now = b[30];
        if (now == RUNS) begins();
        if (now == 7) ends(1);
        if (now == 5) ends(2);
        if (now == 0) ends(3);
        Cluster.state = now;
    }
    show();
}

/* What has come on a link: whole messages, each answered (0: the link is over). */
static int take(int i) {
    ssize_t n = recv(Links[i].fd, Links[i].in + Links[i].have, sizeof Links[i].in - Links[i].have, 0);
    if (n <= 0) return 0;
    Links[i].have += (uint32_t)n;
    while (Links[i].have >= HEADER) {
        uint8_t *m = Links[i].in, answer[HEADER];
        uint32_t size = word(m + 4) + 8;  /* counted from behind itself */
        if (size < HEADER || size > sizeof Links[i].in) return 0;
        if (Links[i].have < size) break;
        if (half(m) == SERVICE && m[14] == 0) {
            memcpy(answer, m, HEADER);
            answer[4] = answer[5] = answer[6] = 0;
            answer[7] = 8;
            answer[14] = 0x80;
            answer[15] = 0;
            request(half(m + 2), m + HEADER, size - HEADER);
            if (send(Links[i].fd, answer, HEADER, 0) != HEADER) return 0;
        }
        Links[i].have -= size;
        memmove(m, m + size, Links[i].have);
    }
    return 1;
}

/* Whether the manager's display process asks for the guidance status, which it gets here when
 * iDrive has none (an error: the car is coded without navigation). */
static int no_guidance(void) {
    static const char kAsked[] = "/dev/shmem/nbt-bridge1-display.want";
    static const char kStatus[] = "/dev/shmem/nbt-bridge1-cds-navigation.guidanceStatus";
    char said[64] = "";
    FILE *f;
    if (access(kAsked, F_OK)) return 0;
    if ((f = fopen(kStatus, "r")) != NULL) {
        if (!fgets(said, sizeof said, f)) said[0] = 0;
        fclose(f);
    }
    if (*said && !strstr(said, "error")) return 1;
    if ((f = fopen(kStatus, "w")) != NULL) {
        fputs("1 {\"guidanceStatus\":0}\n", f);
        fclose(f);
    }
    return 1;
}

static void again(void) {
    char asked[200];
    snprintf(asked, sizeof asked, "%s/sim-kombi.again", Folder);
    if (unlink(asked)) return;
    say("switched off and on", "");
    Cluster.state = Cluster.listed = Cluster.dead = 0;
    Cluster.ending = 5;
    show();
}

int main(int argc, char **argv) {
    struct sockaddr_in at;
    int on = 1, i, awake = 0, door = socket(AF_INET, SOCK_STREAM, 0);
    memset(&at, 0, sizeof at);
    at.sin_family = AF_INET;
    at.sin_port = htons(PORT);
    at.sin_addr.s_addr = inet_addr(argc > 1 ? argv[1] : "160.48.199.96");
    if (argc > 2) Folder = argv[2];
    signal(SIGPIPE, SIG_IGN);
    umask(077);  /* the manager reads no status that others could have written */
    setsockopt(door, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
    if (door < 0 || bind(door, (struct sockaddr *)&at, sizeof at) || listen(door, LINKS)) {
        perror("sim-kombi");
        return 1;
    }
    Cluster.ending = 5;
    for (i = 0; i < LINKS; i++) Links[i].fd = -1;
    say("the cluster listens", "");
    for (;;) {
        struct timeval turn = { 0, awake > 0 ? 10000 : 500000 };  /* asked for, or a moment ago */
        fd_set in;
        int top = door;
        FD_ZERO(&in);
        FD_SET(door, &in);
        for (i = 0; i < LINKS; i++)
            if (Links[i].fd >= 0) {
                FD_SET(Links[i].fd, &in);
                if (Links[i].fd > top) top = Links[i].fd;
            }
        i = select(top + 1, &in, NULL, NULL, &turn);
        awake = no_guidance() ? 500 : awake - 1;
        if (i <= 0) {
            again();
            continue;
        }
        for (i = 0; i < LINKS; i++)
            if (Links[i].fd >= 0 && FD_ISSET(Links[i].fd, &in) && !take(i)) {
                close(Links[i].fd);
                Links[i].fd = -1;
            }
        if (FD_ISSET(door, &in)) {
            int fd = accept(door, NULL, NULL);
            for (i = 0; i < LINKS && Links[i].fd >= 0; i++) {}
            if (fd >= 0 && i == LINKS) close(fd);
            else if (fd >= 0) { Links[i].fd = fd; Links[i].have = 0; }
        }
    }
}
