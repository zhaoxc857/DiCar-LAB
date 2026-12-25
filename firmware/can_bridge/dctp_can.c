#include "dctp_can.h"

#include <string.h>

static uint16_t read_le16(const uint8_t *p)
{
    return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

uint16_t dctp_can_feed(dctp_can_rx_t *rx, uint32_t now_ms, uint16_t id,
                       const uint8_t *data, uint8_t dlc)
{
    if (!rx || !data || id != DCTP_CAN_RX_ID || !dlc || dlc > 8) {
        return 0;
    }
    const uint8_t seq = data[0] >> 4;
    const uint8_t part = data[0] & 15u;
    if (!part && dlc == 3) {
        const uint16_t size = read_le16(data + 1);
        rx->size = size <= DCTP_CAN_MAX_LINE ? size : 0;
        rx->used = 0;
        rx->seq = seq;
        rx->next = 1;
        rx->started = now_ms;
        return 0;
    }
    if (!rx->size || rx->seq != seq || rx->next != part ||
        (uint32_t)(now_ms - rx->started) > 500u) {
        rx->size = 0;
        return 0;
    }
    if (!part) {
        if (dlc != 5 || read_le16(data + 1) != rx->size ||
            read_le16(data + 3) != rx->used) {
            rx->size = 0;
            return 0;
        }
    } else {
        const uint16_t remaining = rx->size - rx->used;
        const uint8_t count = remaining > 7 ? 7 : (uint8_t)remaining;
        if (dlc != count + 1) {
            rx->size = 0;
            return 0;
        }
        memcpy(rx->line + rx->used, data + 1, count);
        rx->used += count;
        if (rx->used == rx->size) {
            rx->size = 0;
            return memchr(rx->line, '\n', rx->used) == rx->line + rx->used - 1 ? rx->used : 0;
        }
    }
    rx->next = (part + 1u) & 15u;
    return 0;
}

bool dctp_can_send(const uint8_t *line, uint16_t size, uint8_t seq, dctp_can_write_t write)
{
    if (!line || !write || !size || size > DCTP_CAN_MAX_LINE ||
        memchr(line, '\n', size) != line + size - 1) {
        return false;
    }
    uint16_t offset = 0;
    const uint8_t prefix = (uint8_t)(seq << 4);
    while (offset < size) {
        uint8_t frame[8] = {prefix, (uint8_t)size, (uint8_t)(size >> 8),
                            (uint8_t)offset, (uint8_t)(offset >> 8)};
        if (!write(DCTP_CAN_TX_ID, frame, offset ? 5 : 3)) {
            return false;
        }
        for (uint8_t part = 1; part <= 15 && offset < size; ++part) {
            const uint16_t remaining = size - offset;
            const uint8_t count = remaining > 7 ? 7 : (uint8_t)remaining;
            frame[0] = prefix | part;
            memcpy(frame + 1, line + offset, count);
            if (!write(DCTP_CAN_TX_ID, frame, count + 1)) {
                return false;
            }
            offset += count;
        }
    }
    return true;
}
