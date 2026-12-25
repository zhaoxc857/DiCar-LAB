/* Host-side driver test for firmware/stm32f103_line_car/dctp_port.c.

 * Validates the P1-4 communication watchdog:
 *   1. tuning control is disabled by default;
 *   2. SET control_enabled=1 enables it;
 *   3. host silence past DCTP_COMMAND_TIMEOUT_MS auto-disables it
 *      (independent of any PC-side shutdown logic);
 *   4. calibration values (base_pwm/kp/kd) survive a watchdog reset;
 *   5. periodic GET keepalive renews the lease while the host is present.
 *
 * Build & run (from the repo root, MSYS2/MinGW gcc):
 *   gcc -Wall -Wextra -Werror \
 *       -Ifirmware/stm32f103_line_car \
 *       -Ifirmware/stm32f103_line_car/host_test \
 *       firmware/stm32f103_line_car/host_test/dctp_port_host_test.c \
 *       firmware/stm32f103_line_car/dctp_port.c \
 *       -o /tmp/dctp_host_test && /tmp/dctp_host_test
 */

#include <stdio.h>
#include <string.h>

#include "main.h" /* HAL stubs: UART_HandleTypeDef / HAL_StatusTypeDef / ... */
#include "dctp_port.h"

UART_HandleTypeDef huart1;

/* ---- HAL stub state -------------------------------------------------- */

static uint8_t *g_rx_target = NULL; /* byte slot handed to HAL_UART_Receive_IT */
static uint8_t g_tx_buf[512];
static size_t g_tx_len = 0;

HAL_StatusTypeDef HAL_UART_Receive_IT(UART_HandleTypeDef *huart,
                                      uint8_t *p_data, uint16_t size)
{
    if ((huart == &huart1) && (size == 1u)) {
        g_rx_target = p_data;
        return HAL_OK;
    }
    return HAL_ERROR;
}

HAL_StatusTypeDef HAL_UART_Transmit_IT(UART_HandleTypeDef *huart,
                                       const uint8_t *p_data, uint16_t size)
{
    if ((huart == &huart1) && (size < sizeof g_tx_buf)) {
        memcpy(g_tx_buf, p_data, size);
        g_tx_len = size;
        g_tx_buf[size] = 0;
        return HAL_OK;
    }
    return HAL_ERROR;
}
/* Feed a JSON-Lines frame byte-by-byte as if from the UART interrupt. */
static void feed_text(const char *text)
{
    for (const char *p = text; *p != '\0'; ++p) {
        if (g_rx_target == NULL) {
            printf("FAIL: RX not armed (HAL_UART_Receive_IT never called)\n");
            return;
        }
        *g_rx_target = (uint8_t)*p;
        HAL_UART_RxCpltCallback(&huart1);
    }
}

static int fail(const char *what)
{
    printf("FAIL: %s\n", what);
    return 1;
}

static int report_frames(void)
{
    dctp_telemetry_t sample = {0x81, -1.5f, -301, 405, 12, 15, 20.5f, 21.0f};
    if (!dctp_port_init()) {
        return fail("cannot initialize telemetry");
    }
    dctp_port_set_telemetry(&sample);
    dctp_port_poll(250u);
    printf("%s", (char *)g_tx_buf);
    HAL_UART_TxCpltCallback(&huart1);
    feed_text("{\"type\":\"HELLO\",\"version\":\"1.4\",\"compact\":false}\n");
    dctp_port_poll(251u);
    printf("%s", (char *)g_tx_buf);
    HAL_UART_TxCpltCallback(&huart1);
    dctp_port_poll(500u);
    printf("%s", (char *)g_tx_buf);
    HAL_UART_TxCpltCallback(&huart1);
    feed_text("{\"type\":\"HELLO\",\"version\":\"1.4\",\"compact\":true}\n");
    dctp_port_poll(501u);
    printf("%s", (char *)g_tx_buf);
    HAL_UART_TxCpltCallback(&huart1);
    for (uint32_t tick = 750u; tick <= 1500u; tick += 250u) {
        dctp_port_poll(tick);
        printf("%s", (char *)g_tx_buf);
        HAL_UART_TxCpltCallback(&huart1);
    }
    /* Discovery must not act as a control keepalive. */
    feed_text("{\"type\":\"SET\",\"key\":\"control_enabled\",\"value\":1}\n");
    dctp_port_poll(1510u);
    HAL_UART_TxCpltCallback(&huart1);
    feed_text("{\"type\":\"HELLO\",\"version\":\"1.4\",\"compact\":true}\n");
    dctp_port_poll(3511u);
    if (dctp_port_get_tuning().enabled) {
        return fail("HELLO renewed the command watchdog");
    }
    HAL_UART_TxCpltCallback(&huart1);
    dctp_port_poll(20000u);
    HAL_UART_TxCpltCallback(&huart1);
    dctp_port_poll(20250u);
    printf("%s", (char *)g_tx_buf);
    return 0;
}

int main(int argc, char **argv)
{
    uint32_t now_ms = 0u;
    if ((argc == 2) && (strcmp(argv[1], "--frames") == 0)) {
        return report_frames();
    }

    if (!dctp_port_init()) {
        return fail("dctp_port_init returned false");
    }
    if (g_rx_target == NULL) {
        return fail("init did not arm the RX byte interrupt");
    }

    /* 1. default disabled */
    if (dctp_port_get_tuning().enabled) {
        return fail("tuning control enabled by default");
    }

    /* 2. SET control_enabled=1 enables tuning */
    feed_text("{\"type\":\"SET\",\"key\":\"control_enabled\",\"value\":1.0,\"seq\":1}\n");
    dctp_port_poll(now_ms);
    if (!dctp_port_get_tuning().enabled) {
        return fail("SET control_enabled did not enable tuning");
    }
    if (g_tx_len == 0u) {
        return fail("MCU did not answer an ACK on the TX line");
    }
    printf("ok: control_enabled SET enabled tuning and MCU replied ACK\n");

    /* 3. silence past the timeout auto-disables (watchdog) */
    now_ms += DCTP_COMMAND_TIMEOUT_MS + 1u;
    dctp_port_poll(now_ms);
    if (dctp_port_get_tuning().enabled) {
        return fail("watchdog did not disable tuning after host silence");
    }
    printf("ok: watchdog auto-disabled after %lu ms of silence\n",
           (unsigned long)(DCTP_COMMAND_TIMEOUT_MS + 1u));

    /* 4. calibration survives a watchdog reset */
    feed_text("{\"type\":\"SET\",\"key\":\"base_pwm\",\"value\":30.0,\"seq\":2}\n");
    dctp_port_poll(now_ms);
    {
        dctp_tuning_t t = dctp_port_get_tuning();
        if (t.base_pwm < 29.9f || t.base_pwm > 30.1f) {
            return fail("SET base_pwm did not take effect");
        }
        if (t.enabled) {
            return fail("a base_pwm SET must not itself enable tuning");
        }
    }
    feed_text("{\"type\":\"SET\",\"key\":\"control_enabled\",\"value\":1.0,\"seq\":3}\n");
    dctp_port_poll(now_ms);
    {
        dctp_tuning_t t = dctp_port_get_tuning();
        if (!t.enabled) {
            return fail("SET control_enabled did not re-enable after watchdog trip");
        }
        if (t.base_pwm < 29.9f || t.base_pwm > 30.1f) {
            return fail("watchdog reset must preserve calibration (base_pwm)");
        }
    }
    printf("ok: calibration survived watchdog reset; explicit re-enable works\n");

    /* 5. periodic GET keepalive renews the lease */
    feed_text("{\"type\":\"SET\",\"key\":\"control_enabled\",\"value\":1.0,\"seq\":4}\n");
    dctp_port_poll(now_ms);
    for (uint32_t step = 1u; step <= 20u; ++step) {
        now_ms += 200u; /* well below the 2000 ms threshold */
        feed_text("{\"type\":\"GET\",\"key\":\"base_pwm\"}\n");
        dctp_port_poll(now_ms);
        if (!dctp_port_get_tuning().enabled) {
            printf("FAIL: GET keepalive did not renew the lease at step %lu\n",
                   (unsigned long)step);
            return 1;
        }
    }
    printf("ok: periodic GET keepalive kept tuning enabled over 20 steps\n");

    /* stop keepalive -> watchdog trips again */
    now_ms += DCTP_COMMAND_TIMEOUT_MS + 1u;
    dctp_port_poll(now_ms);
    if (dctp_port_get_tuning().enabled) {
        return fail("watchdog did not trip after keepalive stopped");
    }

    printf("dctp_port watchdog host test: ALL PASS\n");
    return 0;
}
