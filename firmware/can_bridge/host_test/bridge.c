#include "../dctp_can.h"
#include <stdio.h>

static bool echo(uint16_t id, const uint8_t *data, uint8_t size)
{
    if (id != 0x621u) {
        return false;
    }
    for (uint8_t i = 0; i < size; ++i) {
        printf("%02x", (unsigned)data[i]);
    }
    putchar('\n');
    return true;
}

int main(void)
{
    dctp_can_rx_t rx = {0};
    char input[24];
    uint32_t now = 0;
    while (fgets(input, sizeof input, stdin)) {
        uint8_t data[8], count = 0;
        unsigned value;
        while (count < 8 && sscanf(input + 2 * count, "%2x", &value) == 1) {
            data[count++] = (uint8_t)value;
        }
        uint16_t size = dctp_can_feed(&rx, now++, 0x620u, data, count);
        if (size && !dctp_can_send(rx.line, size, 13, echo)) {
            return 1;
        }
    }
    return 0;
}
