#ifndef DCTP_CAN_H
#define DCTP_CAN_H

#include <stdbool.h>
#include <stdint.h>

#define DCTP_CAN_RX_ID 0x620u
#define DCTP_CAN_TX_ID 0x621u
#define DCTP_CAN_MAX_LINE 1024u

/* Zero-initialize once. On success consume exactly the returned byte count
 * from line (includes LF, no trailing NUL) before feeding another frame. */
typedef struct {
    uint8_t line[DCTP_CAN_MAX_LINE];
    uint16_t size, used;
    uint8_t seq, next;
    uint32_t started;
} dctp_can_rx_t;

/* Call only for standard CAN data frames, never RTR or extended frames. */
uint16_t dctp_can_feed(dctp_can_rx_t *rx, uint32_t now_ms, uint16_t id,
                       const uint8_t *data, uint8_t dlc);

/* The driver must copy the frame before returning. False aborts this line. */
typedef bool (*dctp_can_write_t)(uint16_t id, const uint8_t *data, uint8_t dlc);
bool dctp_can_send(const uint8_t *line, uint16_t size, uint8_t seq, dctp_can_write_t write);

#endif
