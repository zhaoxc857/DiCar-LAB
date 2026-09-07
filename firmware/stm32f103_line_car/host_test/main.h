#ifndef DCTP_HOST_TEST_MAIN_H
#define DCTP_HOST_TEST_MAIN_H

/* Minimal HAL/CMSIS stub so dctp_port.c compiles and runs on the host
 * (no real STM32 hardware). Kept in host_test/ and injected via -I. */

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    void *instance;
} UART_HandleTypeDef;

typedef enum {
    HAL_OK = 0,
    HAL_ERROR = 1,
    HAL_BUSY = 2,
    HAL_TIMEOUT = 3,
} HAL_StatusTypeDef;

/* dctp_port.c references `extern UART_HandleTypeDef huart1;` — provided
 * by dctp_port_host_test.c. */
extern UART_HandleTypeDef huart1;

/* CMSIS IRQ primitives: no-ops on the host. */
static inline uint32_t __get_PRIMASK(void) { return 0u; }
static inline void __disable_irq(void) {}
static inline void __enable_irq(void) {}

/* UART HAL entry points implemented by dctp_port_host_test.c: the RX one
 * captures the target byte pointer so the test can feed bytes as if they
 * arrived from the interrupt; the TX one records the last frame for
 * optional assertion. dctp_port.c also defines HAL_UART_RxCpltCallback. */
HAL_StatusTypeDef HAL_UART_Receive_IT(UART_HandleTypeDef *huart,
                                      uint8_t *p_data, uint16_t size);
HAL_StatusTypeDef HAL_UART_Transmit_IT(UART_HandleTypeDef *huart,
                                       const uint8_t *p_data, uint16_t size);
/* dctp_port.c implements the completion callbacks; declared here so the
 * host test can call them without -Wimplicit-function-declaration. */
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart);
void HAL_UART_TxCpltCallback(UART_HandleTypeDef *huart);

#endif
