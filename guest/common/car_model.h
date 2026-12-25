/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The car on the simulated MOST bus: the values its FBlocks hold, how it answers a unit's
 * commands to them, its clock and its controller. Shared by the bus of the QNX units
 * (sim_most.c) and the EntryNav2's (guest/entrynav2/sim_car.c), each of which carries the
 * messages its own way and defines, after this file:
 *
 *   car_report(to, value)   a value's status message to the unit
 *   car_store(...)          car_put, and whatever its registry of FBlocks needs
 *   car_sound(to, id, on)   an audio connection built or removed, where the car has them
 */
#ifndef NBT_SIM_CAR_MODEL_H
#define NBT_SIM_CAR_MODEL_H
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CAR_VALUES 64

struct most_msg {
    uint32_t type;
    int32_t  vtag;
    uint32_t vval;
    uint16_t dst, src;
    uint8_t  fblock, inst;
    uint16_t fn;
    uint8_t  op;
    uint32_t tag;
    int32_t  len;
    uint8_t *data;
};

#define CAR_DATA 128
struct car_value { uint8_t fblock, inst; uint16_t fn; int len; uint8_t data[CAR_DATA]; };

static struct { struct car_value values[CAR_VALUES]; int nvalues; } Car;

static void car_report(void *to, const struct car_value *v);
static int car_store(uint8_t fblock, uint8_t inst, uint16_t fn, const uint8_t *data, int len, struct car_value **out);

static void car_sound(void *to, uint16_t id, int on);

static void describe(char *buf, size_t size, const struct most_msg *m) {
    int i, n = snprintf(buf, size, "%04X>%04X %02X.%02X fn %03X op %X len %d", m->src, m->dst,
                        m->fblock, m->inst, m->fn, m->op, (int)m->len);
    for (i = 0; i < m->len && i < 24 && n > 0 && (size_t)n + 4 < size; i++)
        n += snprintf(buf + n, size - (size_t)n, "%s%02X", i ? " " : ": ", m->data[i]);
    if (i < m->len && n > 0 && (size_t)n + 4 < size) snprintf(buf + n, size - (size_t)n, " ..");
}

static struct car_value *car_value(uint8_t fblock, uint8_t inst, uint16_t fn) {
    int i;
    for (i = 0; i < Car.nvalues; i++)
        if (Car.values[i].fblock == fblock && Car.values[i].inst == inst && Car.values[i].fn == fn) return &Car.values[i];
    return NULL;
}

/* Keeps a value; -1 when there is no room. */
static int car_put(uint8_t fblock, uint8_t inst, uint16_t fn, const uint8_t *data, int len, struct car_value **out) {
    struct car_value *v = car_value(fblock, inst, fn);
    if (!v) {
        if (Car.nvalues == CAR_VALUES) return -1;
        v = &Car.values[Car.nvalues++];
        v->fblock = fblock; v->inst = inst; v->fn = fn;
    }
    v->len = len > (int)sizeof v->data ? (int)sizeof v->data : len;
    memcpy(v->data, data, (size_t)v->len);
    if (out) *out = v;
    return 0;
}

/* Whether a command asks for this value. */
static int car_wanted(const struct car_value *v, const struct most_msg *m) {
    int j;
    if (v->fblock != m->fblock || v->inst != m->inst) return 0;
    if (m->fn == v->fn && m->op == 1) return 1;
    if (m->fn != 0x001 || (m->op != 0 && m->op != 2) || m->len < 3) return 0;
    if (m->data[0] == 0) return 1;
    for (j = 3; m->data[0] == 1 && j + 1 < m->len; j += 2)
        if (((m->data[j] << 8 | m->data[j + 1]) & 0xfff) == v->fn) return 1;
    return 0;
}

enum { CAR_NOT_MINE, CAR_ASKED, CAR_SET, CAR_NOTHING };

/* What a command is to the car: another node's, a question it has the answer to, a value
 * set (a property, not the notification matrix nor the function list), or nothing it knows. */
static int car_understands(const struct most_msg *m) {
    int i, mine = 0, asked = 0;
    if (m->op >= 9) return CAR_NOT_MINE;
    for (i = 0; i < Car.nvalues; i++) {
        if (Car.values[i].fblock == m->fblock && Car.values[i].inst == m->inst) mine = 1;
        asked += car_wanted(&Car.values[i], m);
    }
    if (!mine) return CAR_NOT_MINE;
    if ((m->op == 0 || m->op == 2) && m->fn > 0x001 && m->len > 0) return CAR_SET;
    return asked ? CAR_ASKED : CAR_NOTHING;
}

#ifdef CAR_CCS
static int ccs_config(void *to, const struct most_msg *m);
#endif
static int phone_asked(void *to, const struct most_msg *m);
#ifdef __X86__
static int early_video(void *to, const struct most_msg *m);
#endif

/*
 * A command to an FBlock the car holds values of: a Get gives the value, a notification
 * request (function 001, Set: what to do, the device, the functions; 0 = all of them,
 * 1 = these) gives each one asked for, as the FBlock would. A Set of another function is
 * kept as its value, and reported when the car had it or it is a SetGet. Anything else the
 * car takes and leaves unanswered.
 */
static void car_answer(void *to, const struct most_msg *m) {
    int i;
#ifdef CAR_CCS
    if (car_understands(m) == CAR_SET && ccs_config(to, m)) return;
#endif
    if (car_understands(m) == CAR_SET && phone_asked(to, m)) return;
#ifdef __X86__
    if (car_understands(m) == CAR_SET && early_video(to, m)) return;
#endif
    if (car_understands(m) == CAR_SET) {
        int known = car_value(m->fblock, m->inst, m->fn) != NULL;
        struct car_value *v = NULL;
        /* A value the car has reports its change; one a client alone names is only kept. */
        if (car_store(m->fblock, m->inst, m->fn, m->data, m->len, &v) >= 0 && (known || m->op == 2)) car_report(to, v);
        return;
    }
    for (i = 0; i < Car.nvalues; i++)
        if (car_wanted(&Car.values[i], m)) car_report(to, &Car.values[i]);
}

/*
 * The cluster's time of day, KombiInterface (E0.00) ShowTimeDate (515), as iDrive reads
 * it: a word it does not use, flags (bit 0: valid), hour, minute, second, day, weekday
 * (1-7, Monday first), month, year (2 bytes). The guest's clock holds the host's local
 * time (sim-rtc), so its UTC fields are the host's.
 */
static int car_time(uint8_t data[11]) {
    time_t now = time(NULL);
    struct tm tm;
    gmtime_r(&now, &tm);
    data[0] = 0; data[1] = 0; data[2] = 0x01;
    data[3] = (uint8_t)tm.tm_hour; data[4] = (uint8_t)tm.tm_min; data[5] = (uint8_t)tm.tm_sec;
    data[6] = (uint8_t)tm.tm_mday; data[7] = (uint8_t)(tm.tm_wday ? tm.tm_wday : 7);
    data[8] = (uint8_t)(tm.tm_mon + 1);
    data[9] = (uint8_t)((tm.tm_year + 1900) >> 8); data[10] = (uint8_t)(tm.tm_year + 1900);
    return 11;
}

/* `clock <seconds>`: the guest's clock, in the same local time counted from 1970 (after a
 * snapshot it stands at the time of that). iDrive hears of it within a second. */
static int clock_command(const char *cmd, const char *arg) {
    struct timespec now;
    if (strcmp(cmd, "clock")) return 0;
    memset(&now, 0, sizeof now);
    now.tv_sec = (time_t)strtoul(arg, NULL, 10);
    return now.tv_sec > 1600000000 && !clock_settime(CLOCK_REALTIME, &now) ? 1 : -1;
}

/*
 * The controller as NBT EVO's iDrive and NBT Manager read it: CentralControlSystem35up,
 * FBlock E5 instance 03 on the car's node, reports RotaryEncoderState (C46, 8 bytes: counter,
 * position (2, absolute), press, tilt (0 centred, 1 up, 4 right, 7 down, 10 left), 3 unused;
 * iDrive drops a shorter one and keeps asking) and PushButtonsState (C47: one byte a key,
 * MENU, BACK, OPTION first). Both are values of the car, so a notification request gets
 * the state.
 */
static unsigned Controller_reports;  /* so far: the same key twice says the same twice */

static void controller_report(void *to, uint8_t inst, uint16_t fn, const uint8_t *data, int len) {
    struct car_value *v = NULL;
    Controller_reports++;
    if (car_store(0xe5, inst, fn, data, len, &v) >= 0) car_report(to, v);
}

/* `[down|up]` after `push` or a key: pressed (1), released (0) or both, a press then a
 * release (-1); -2 for another word. */
static int held_arg(const char *rest) {
    rest += strspn(rest, " \t");
    return !*rest ? -1 : !strcmp(rest, "down") ? 1 : !strcmp(rest, "up") ? 0 : -2;
}

/* `key <name> [down|up]`: the key's index in kKeys; -1 for no such key. */
static int key_arg(const char *arg, int *state) {
    static const char *const kKeys[] = { "menu", "back", "option" };
    size_t n = strcspn(arg, " \t");
    int i;
    *state = held_arg(arg + n);
    if (*state == -2) return -1;
    for (i = 0; i < 3; i++)
        if (strlen(kKeys[i]) == n && !strncmp(arg, kKeys[i], n)) return i;
    return -1;
}

#ifdef CAR_CCS
/*
 * NBT's controller: CentralControlSystem, FBlock E5 instance 01, reports
 * the knob's position in ccsRotaryEncoder (C10, 7 bytes: from, to, the handle of the
 * configuration it counts by (FF: none), position (2), 1E, 0 (else a new base)) and each
 * key in ccsPushButton (C20, 7 bytes: from, to, 0, state (1 pressed, 0 released), direction
 * (tilt: 1 up, 2 right, 4 down, 8 left), cluster (1E the press, sensor 1; 1D the tilt; 00
 * the hard keys, sensor bit 1 MENU, 2 BACK, 4 OPTION), sensor). From: the controller, 01;
 * to: iDrive, 1D, which takes no other.
 */
enum { CCS_CONTROLLER = 0x01, CCS_IDRIVE = 0x1d };
static struct { uint16_t position; uint8_t handle; } Knob = { 0x7fff, 0 };

static void ccs_knob(void *to) {
    uint8_t b[7] = { CCS_CONTROLLER, CCS_IDRIVE, 0, 0, 0, 0x1e, 0 };
    b[2] = Knob.handle; b[3] = (uint8_t)(Knob.position >> 8); b[4] = (uint8_t)Knob.position;
    controller_report(to, 0x01, 0xc10, b, sizeof b);
}

/*
 * iDrive setting the knob up, ccsRotaryEncoderConfig (C30, 9 bytes: from, to, handle, 0,
 * detents (2, 0: no end), the position to count from (2), 1E): the controller answers with
 * the same, from itself, and counts from there. Unanswered, iDrive asks again for ever.
 */
static int ccs_config(void *to, const struct most_msg *m) {
    uint8_t b[9];
    if (m->fblock != 0xe5 || m->inst != 0x01 || m->fn != 0xc30 || m->len != (int)sizeof b) return 0;
    memcpy(b, m->data, sizeof b);
    b[0] = m->data[1]; b[1] = m->data[0];
    controller_report(to, 0x01, 0xc30, b, sizeof b);
    Knob.handle = b[2]; Knob.position = (uint16_t)(b[6] << 8 | b[7]);
    ccs_knob(to);
    return 1;
}

static void ccs_button(void *to, int state, uint8_t direction, uint8_t cluster, uint8_t sensor) {
    uint8_t b[7] = { CCS_CONTROLLER, CCS_IDRIVE, 0, 0, 0, 0, 0 };
    b[5] = cluster; b[6] = sensor;
    if (state != 0) {
        b[3] = 1; b[4] = direction;
        controller_report(to, 0x01, 0xc20, b, sizeof b);
    }
    if (state != 1) {  /* held: up by a later command */
        b[3] = 0; b[4] = 0;
        controller_report(to, 0x01, 0xc20, b, sizeof b);
    }
}

static int controller_command(void *to, const char *cmd, const char *arg) {
    if (!strcmp(cmd, "turn")) {
        Knob.position = (uint16_t)(Knob.position + atoi(arg));
        ccs_knob(to);
    } else if (!strcmp(cmd, "push")) {
        int state = held_arg(arg);
        if (state == -2) return -1;
        ccs_button(to, state, 0, 0x1e, 0x01);
    } else if (!strcmp(cmd, "tilt")) {
        uint8_t d = !strcmp(arg, "up") ? 1 : !strcmp(arg, "right") ? 2 : !strcmp(arg, "down") ? 4 : !strcmp(arg, "left") ? 8 : 0;
        if (!d) return -1;
        ccs_button(to, -1, d, 0x1d, 0);
    } else if (!strcmp(cmd, "key")) {
        int state, k = key_arg(arg, &state);
        if (k < 0) return -1;
        ccs_button(to, state, 0, 0, (uint8_t)(1u << k));
    } else return 0;
    return 1;
}
#else
static int controller_command(void *to, const char *cmd, const char *arg) {
    static uint16_t position = 100;
    static uint8_t counter;
    static int held;  /* the knob: every report of it says so, one of a turn too */
    uint8_t knob[8] = { 0, 0, 0, 0, 0, 0, 0, 0 }, keys[7] = { 0, 0, 0, 0, 0, 0, 0 };
    int press = 0, tilt = 0, key = -1, state = -1;

    if (!strcmp(cmd, "turn")) position = (uint16_t)(position + atoi(arg));
    else if (!strcmp(cmd, "push")) {
        state = held_arg(arg);
        if (state == -2) return -1;
        held = state == 1;
        press = state < 0;
    }
    else if (!strcmp(cmd, "tilt")) {
        tilt = !strcmp(arg, "up") ? 1 : !strcmp(arg, "right") ? 4 : !strcmp(arg, "down") ? 7 : !strcmp(arg, "left") ? 10 : 0;
        if (!tilt) return -1;
    } else if (!strcmp(cmd, "key")) {
        key = key_arg(arg, &state);
        if (key < 0) return -1;
    } else return 0;

    if (key >= 0) {
        if (state != 0) {
            keys[key] = 1;
            controller_report(to, 0x03, 0xc47, keys, sizeof keys);
        }
        if (state != 1) {  /* held: up by a later command */
            keys[key] = 0;
            controller_report(to, 0x03, 0xc47, keys, sizeof keys);
        }
        return 1;
    }
    knob[0] = counter++; knob[1] = (uint8_t)(position >> 8); knob[2] = (uint8_t)position;
    knob[3] = (uint8_t)(press || held); knob[4] = (uint8_t)tilt;
    controller_report(to, 0x03, 0xc46, knob, sizeof knob);
    if (press || tilt) {
        knob[0] = counter++; knob[3] = (uint8_t)held; knob[4] = 0;
        controller_report(to, 0x03, 0xc46, knob, sizeof knob);
    }
    return 1;
}
#endif

/*
 * ---- what takes the screen or the sound from an application, as in a car ----
 *
 * Reverse gear: GearBox (05.00, 228), then the parking computer (CANDevicesParkingFunctions,
 * C0.03) asks for iDrive's parking screen: ParkingActivationMode (C22: what to show, 1 the
 * distances; whether the screen is asked for) and PDCStatusFunction (C27: the sensors are on).
 * Its screen stands until the computer takes the request back.
 */
enum { GEAR_REVERSE = 2 };

static void car_say(void *to, uint8_t fblock, uint8_t inst, uint16_t fn, const uint8_t *data, int len) {
    struct car_value *v = NULL;
    if (car_store(fblock, inst, fn, data, len, &v) >= 0) car_report(to, v);
}

static void reverse(void *to, int on) {
    static uint8_t before = 3;  /* the gear to go back to: park */
    const struct car_value *gear = car_value(0x05, 0x00, 0x228);
    uint8_t now = gear && gear->len ? gear->data[0] : before, sensors = (uint8_t)on, screen[2] = { 1, (uint8_t)on };
    if (on && now != GEAR_REVERSE) before = now;
    if (on || now == GEAR_REVERSE) {
        now = on ? GEAR_REVERSE : before;
        car_say(to, 0x05, 0x00, 0x228, &now, 1);
    }
    car_say(to, 0xc0, 0x03, 0xc27, &sensors, 1);
    car_say(to, 0xc0, 0x03, 0xc22, screen, sizeof screen);
}

/*
 * The driver's telephone (Telephone, 50.02: the one over Bluetooth) with one call: CallInfo
 * (25A: two position bytes, then number and name of each call, texts as one byte of encoding,
 * the characters, a zero) and CallState (253: two position bytes, then state and mode of each).
 * iDrive's own screen answers with AcceptCall (255) and HangupCall (251): the call follows.
 * Its sound is on a connection of its own, which interrupts the music.
 */
enum { PHONE = 0x50, PHONE_INST = 0x02, CALL_IDLE = 0, CALL_RINGING = 1, CALL_ACTIVE = 2 };
enum { SOUND_RINGING = 0x93, SOUND_CALL = 0x90, SOUND_GUIDANCE = 0x58 };
static int Call_state;

static void call_to(void *to, int state) {
    uint8_t row[4] = { 0, 0, (uint8_t)state, 0 };
    if (state == Call_state) return;
    if (state == CALL_IDLE || state == CALL_ACTIVE) car_sound(to, SOUND_RINGING, 0);
    if (state == CALL_IDLE) car_sound(to, SOUND_CALL, 0);
    if (state != CALL_IDLE) car_sound(to, state == CALL_ACTIVE ? SOUND_CALL : SOUND_RINGING, 1);
    Call_state = state;
    car_say(to, PHONE, PHONE_INST, 0x253, row, sizeof row);
}

static void call_from(void *to, const char *name) {
    static const char kNumber[] = "0123456";
    uint8_t info[CAR_DATA] = { 0, 0, 1 };
    int n = 3;
    memcpy(info + n, kNumber, sizeof kNumber);
    n += (int)sizeof kNumber;
    n += snprintf((char *)info + n, 60, "\001%s", *name ? name : "Anna") + 1;
    if (n > 3 + (int)sizeof kNumber + 60) n = 3 + (int)sizeof kNumber + 60;  /* cut, with its zero */
    car_say(to, PHONE, PHONE_INST, 0x25a, info, n);
    call_to(to, CALL_RINGING);
}

/* iDrive accepting or ending the call, on its screen; 1 when it was that. */
static int phone_asked(void *to, const struct most_msg *m) {
    if (m->fblock != PHONE || m->inst != PHONE_INST) return 0;
    if (m->fn == 0x255 && Call_state == CALL_RINGING) call_to(to, CALL_ACTIVE);
    else if (m->fn == 0x251) call_to(to, CALL_IDLE);
    else return m->fn == 0x255;
    return 1;
}

#ifdef __X86__
/*
 * The program that shows the reversing camera while NBT starts (EarlyVideoControl, D9.01). It
 * runs until iDrive tells it to stop (EarlyVideoApplicationStatus, 200: iDrive sets 1, then 3
 * once it has stopped). iDrive's parking screen stays closed until both are answered. An iDrive
 * that starts again finds it running again, else it never asks and shows no parking screen.
 */
enum { EARLY_VIDEO = 0xd9, EARLY_STOP = 1, EARLY_STOPPED = 2, EARLY_RUNS = 4 };

static void early_video_again(void) {
    static const uint8_t kRuns[] = { EARLY_RUNS };
    car_store(EARLY_VIDEO, 0x01, 0x200, kRuns, sizeof kRuns, NULL);
}

static int early_video(void *to, const struct most_msg *m) {
    uint8_t now;
    if (m->fblock != EARLY_VIDEO || m->fn != 0x200) return 0;
    now = m->data[0] == EARLY_STOP ? EARLY_STOPPED : m->data[0];
    car_say(to, EARLY_VIDEO, m->inst, 0x200, &now, 1);
    return 1;
}
#endif

/* `reverse on|off`, `rpm <n>` (EngineSpeed2, in quarters: the car data engine.RPMSpeed),
 * `call ring [<name>]|accept|end`, `guidance on|off` (a spoken prompt, where the car has audio
 * connections): 1 done, 0 another command, -1 wrong words. */
static int interrupt_command(void *to, const char *cmd, const char *arg) {
    int on = !strcmp(arg, "on");
    if (!strcmp(cmd, "reverse") && (on || !strcmp(arg, "off"))) {
        reverse(to, on);
        return 1;
    }
    if (!strcmp(cmd, "rpm")) {
        char *end;
        long n = strtol(arg, &end, 10);
        uint8_t speed[4] = { (uint8_t)(n * 4 >> 8), (uint8_t)(n * 4), 0, 0 };
        if (end == arg || *end || n < 0 || n > 16000) return -1;
        car_say(to, 0x05, 0x00, 0xcd0, speed, sizeof speed);
        return 1;
    }
    if (!strcmp(cmd, "call")) {
        size_t n = strcspn(arg, " \t");
        if (n == 4 && !strncmp(arg, "ring", 4)) call_from(to, arg + 4 + strspn(arg + 4, " \t"));
        else if (!strcmp(arg, "accept") && Call_state == CALL_RINGING) call_to(to, CALL_ACTIVE);
        else if (!strcmp(arg, "end")) call_to(to, CALL_IDLE);
        else return -1;
        return 1;
    }
#ifdef CAR_CONNECTIONS
    if (!strcmp(cmd, "guidance") && (on || !strcmp(arg, "off"))) {
        car_sound(to, SOUND_GUIDANCE, on);
        return 1;
    }
#endif
    return !strcmp(cmd, "reverse") || !strcmp(cmd, "guidance") ? -1 : 0;
}

/* The car at rest: its power mode, ignition, speed, temperature, controller and cluster. */
static void car_defaults(void) {
    {
        /* SystemFunctions (D1.02) PowerStateDetailed: full on, the driver in the car. */
        static const uint8_t kFullOn[] = { 0x63 };
        static const uint8_t kRest[7] = { 0, 0, 0, 0, 0, 0, 0 };
        static const uint8_t kKnob[8] = { 0, 0, 100, 0, 0, 0, 0, 0 };
        static const uint8_t kMonitorOn[] = { 0x01 };
        /* PowerState (430): full on, the user in the car, as 434 says; iDrive asks every 16 s. */
        static const uint8_t kPowerOn[] = { 0x03 };
        /* Vehicle (05.00) TerminalStatus (21F): ignition on (terminal 15). The first byte is
         * the terminal (6, 7 off; 8, 9 R; 10, 12 15; 13 50). Without it iDrive keeps the
         * terminal off and My Vehicle's rows say "Function currently not available". */
        static const uint8_t kTerminal15[] = { 0x0a, 0x00, 0x00 };
        car_store(0xd1, 0x02, 0x434, kFullOn, sizeof kFullOn, NULL);
        car_store(0xd1, 0x02, 0x430, kPowerOn, sizeof kPowerOn, NULL);
        car_store(0x05, 0x00, 0x21f, kTerminal15, sizeof kTerminal15, NULL);
        /* UserMonitorControl: the display is there. Without it iDrive keeps its picture as it
         * is and a key only asks for the display. */
        car_store(0xd1, 0x02, 0x432, kMonitorOn, sizeof kMonitorOn, NULL);
        /* Vehicle (05.00) CarSpeed2 (621): u16, 1/64 km/h (car data driving.speedActual):
         * standing still; without it the manager opens for no phone ("not stopped"). CarSpeed
         * (221) the same; iDrive doesn't ask for it. GearBox (228): the car data driving.gear,
         * 1 neutral, 2 reverse, 3 park, from 4 forward. Climate (71.00) TemperatureExterior (256): u8, half degrees from
         * -40 (sensors.temperatureExterior; FF none): 20 °C. */
        static const uint8_t kStill[] = { 0x00, 0x00 };
        static const uint8_t kPark[] = { 0x03 };
        static const uint8_t kOutside[] = { 0x78 };
        car_store(0x05, 0x00, 0x221, kStill, sizeof kStill, NULL);
        car_store(0x05, 0x00, 0x621, kStill, sizeof kStill, NULL);
        car_store(0x05, 0x00, 0x228, kPark, sizeof kPark, NULL);
        car_store(0x71, 0x00, 0x256, kOutside, sizeof kOutside, NULL);
        /* The controller at rest: its knob (C46) and its keys (C47); the older one's
         * (C10, C20). */
#ifdef CAR_CCS
        static const uint8_t kCcsKnob[7] = { CCS_CONTROLLER, CCS_IDRIVE, 0, 0x7f, 0xff, 0x1e, 0 };
        static const uint8_t kCcsKeys[7] = { CCS_CONTROLLER, CCS_IDRIVE, 0, 0, 0, 0, 0 };
        (void)kKnob; (void)kRest;
        car_store(0xe5, 0x01, 0xc10, kCcsKnob, sizeof kCcsKnob, NULL);
        car_store(0xe5, 0x01, 0xc20, kCcsKeys, sizeof kCcsKeys, NULL);
#else
        car_store(0xe5, 0x03, 0xc46, kKnob, sizeof kKnob, NULL);
        car_store(0xe5, 0x03, 0xc47, kRest, 7, NULL);
#endif
    }
    {
        /* The parking computer: there, with nothing to show (ParkingFunctionsAvailable, C06: the
         * distances). The telephone: connected (PhoneConnectionStatus, 700), no call. */
        static const uint8_t kDistances[] = { 0x01 }, kNoScreen[] = { 0, 0 }, kOff[] = { 0 }, kOn[] = { 1 };
        static const uint8_t kNoCall[] = { 0, 0, CALL_IDLE, 0 };
        car_store(0xc0, 0x03, 0xc06, kDistances, sizeof kDistances, NULL);
        car_store(0xc0, 0x03, 0xc22, kNoScreen, sizeof kNoScreen, NULL);
        car_store(0xc0, 0x03, 0xc27, kOff, sizeof kOff, NULL);
        car_store(PHONE, PHONE_INST, 0x700, kOn, sizeof kOn, NULL);
        car_store(PHONE, PHONE_INST, 0x253, kNoCall, sizeof kNoCall, NULL);
    }
#ifdef __X86__
    early_video_again();
#endif
    {
        /* The cluster (E0.00): its time of day (ShowTimeDate), and the trip computer's
         * averages (BordcomputerAverage, 509: five words, then two codes iDrive needs
         * non-zero to show them; tenths. Words 2 and 3 are average speeds, 4 and 5
         * consumptions: the On-board computer shows 2 and 4, the My Vehicle tile 3 and 5):
         * 48.5 km/h, 7.4 l/100 km. */
        static const uint8_t kAverage[12] = { 0x00, 0x01, 0x01, 0xe5, 0x01, 0xe5, 0x00, 0x4a, 0x00, 0x4a, 0x01, 0x01 };
        uint8_t now[11];
        car_store(0xe0, 0x00, 0x515, now, car_time(now), NULL);
        car_store(0xe0, 0x00, 0x509, kAverage, sizeof kAverage, NULL);
    }
}
#endif
