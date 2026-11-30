/*
 * Host test for the SOS path of the collar (no hardware, no ESP-IDF):
 * button_logic.c (short press vs hold 3 s) + sos.c (latched, 3 repeats with
 * the same ts_ms, cleared by reset).
 *
 *   gcc -std=c11 -Wall -Wextra -Werror -Itests_host/stubs -Ipulsera/main \
 *       tests_host/test_sos.c pulsera/main/button_logic.c pulsera/main/sos.c \
 *       -o /tmp/test_sos && /tmp/test_sos
 */
#include <stdio.h>
#include <stdlib.h>

#include "button_logic.h"
#include "sos.h"

static int failures;
#define CHECK(cond, ...)                                  \
    do {                                                  \
        if (!(cond)) {                                    \
            failures++;                                   \
            printf("FAIL %s:%d: ", __FILE__, __LINE__);   \
            printf(__VA_ARGS__);                          \
            printf("\n");                                 \
        }                                                 \
    } while (0)

#define TICK_MS 10u /* main loop period */

typedef struct {
    int shorts, longs;
    uint32_t long_at_ms;
} press_result_t;

/* Hold the button for hold_ms (optionally bouncing at the edges), then release. */
static press_result_t press(uint32_t *t, uint32_t hold_ms, bool bounce)
{
    static button_logic_t b;
    static bool inited;
    if (!inited) {
        button_logic_init(&b);
        inited = true;
    }
    press_result_t r = {0};
    uint32_t start = *t;
    const uint32_t idle_after = 200;
    for (uint32_t el = 0; el < hold_ms + idle_after; el += TICK_MS, *t += TICK_MS) {
        bool raw = el < hold_ms;
        if (bounce && (el == TICK_MS || el == hold_ms + TICK_MS)) {
            raw = !raw; /* one bouncing sample right after each edge */
        }
        button_event_t ev = button_logic_update(&b, raw, *t);
        if (ev == BUTTON_EVENT_SHORT) {
            r.shorts++;
        } else if (ev == BUTTON_EVENT_LONG) {
            r.longs++;
            r.long_at_ms = *t - start;
        }
    }
    return r;
}

static void test_button(void)
{
    uint32_t t = 1000;
    press_result_t r;

    r = press(&t, 200, false);
    CHECK(r.shorts == 1 && r.longs == 0, "short 200 ms: shorts=%d longs=%d", r.shorts, r.longs);

    r = press(&t, 200, true);
    CHECK(r.shorts == 1 && r.longs == 0, "short with bounce: shorts=%d longs=%d", r.shorts, r.longs);

    r = press(&t, 2500, false);
    CHECK(r.shorts == 1 && r.longs == 0, "2.5 s is still short: shorts=%d longs=%d", r.shorts, r.longs);

    r = press(&t, 5000, false);
    CHECK(r.longs == 1 && r.shorts == 0, "hold 5 s: one LONG and no SHORT on release: shorts=%d longs=%d",
          r.shorts, r.longs);
    CHECK(r.long_at_ms >= BUTTON_LONG_PRESS_MS && r.long_at_ms <= BUTTON_LONG_PRESS_MS + 100,
          "LONG fires while held, at ~3 s: %u ms", (unsigned)r.long_at_ms);

    r = press(&t, 30, false); /* a glitch shorter than the debounce */
    CHECK(r.shorts == 0 && r.longs == 0, "30 ms glitch ignored: shorts=%d longs=%d", r.shorts, r.longs);

    r = press(&t, 300, false); /* works normally after a long press */
    CHECK(r.shorts == 1 && r.longs == 0, "short after long: shorts=%d longs=%d", r.shorts, r.longs);
}

/* ---------- SOS ---------- */
#define MAX_SENT 16
static fall_event_t sent[MAX_SENT];
static int n_sent;
static void capture(const fall_event_t *ev)
{
    if (n_sent < MAX_SENT) {
        sent[n_sent] = *ev;
    }
    n_sent++;
}

static void run_loop(uint32_t *t, uint32_t ms)
{
    for (uint32_t el = 0; el < ms; el += TICK_MS, *t += TICK_MS) {
        sos_service(*t);
    }
}

static void test_sos(void)
{
    uint32_t t = 50000;
    n_sent = 0;
    sos_init(capture);
    CHECK(!sos_active(), "starts inactive");

    sos_trigger(t, FALL_STATE_IDLE);
    uint32_t ts = t;
    CHECK(sos_active(), "active after trigger");
    CHECK(n_sent == 1, "first send is immediate: %d", n_sent);

    run_loop(&t, 10000);
    CHECK(n_sent == SOS_REPEATS, "exactly %d sends in total: %d", SOS_REPEATS, n_sent);
    for (int i = 0; i < n_sent && i < MAX_SENT; i++) {
        CHECK(sent[i].type == FALL_EVENT_SOS, "send %d type=%d", i, (int)sent[i].type);
        CHECK(sent[i].ts_ms == ts, "send %d keeps ts_ms (dedupe): %u vs %u", i, (unsigned)sent[i].ts_ms,
              (unsigned)ts);
        CHECK(sent[i].state_after == FALL_STATE_IDLE, "send %d state", i);
    }
    CHECK(sos_active(), "stays latched after the repeats");

    /* A second long press while latched doesn't start a new SOS. */
    sos_trigger(t, FALL_STATE_IDLE);
    run_loop(&t, 5000);
    CHECK(n_sent == SOS_REPEATS, "re-trigger while active ignored: %d", n_sent);

    sos_clear();
    CHECK(!sos_active(), "cleared by reset");
    run_loop(&t, 5000);
    CHECK(n_sent == SOS_REPEATS, "nothing sent after clear: %d", n_sent);

    /* A new SOS after the reset gets a new ts_ms. */
    sos_trigger(t, FALL_STATE_WARMUP);
    CHECK(n_sent == SOS_REPEATS + 1 && sent[SOS_REPEATS].ts_ms == t && sent[SOS_REPEATS].ts_ms != ts,
          "new SOS after clear, new ts_ms");

    /* Clearing in the middle of the repeats stops them. */
    run_loop(&t, 1000);
    sos_clear();
    int before = n_sent;
    run_loop(&t, 5000);
    CHECK(n_sent == before, "clear stops pending repeats: %d -> %d", before, n_sent);

    /* uint32 ms wraps after ~49 days: repeats still go out. */
    t = 0xFFFFFFFFu - 500u;
    n_sent = 0;
    sos_trigger(t, FALL_STATE_IDLE);
    run_loop(&t, 3000);
    CHECK(n_sent == SOS_REPEATS, "repeats across the ms wrap: %d", n_sent);
    sos_clear();
}

int main(void)
{
    test_button();
    test_sos();
    if (failures) {
        printf("%d check(s) failed\n", failures);
        return EXIT_FAILURE;
    }
    printf("test_sos: OK (button short/long/bounce, SOS repeats/dedupe/latch/clear/wrap)\n");
    return EXIT_SUCCESS;
}
