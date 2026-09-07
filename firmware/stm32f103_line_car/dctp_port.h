#ifndef DCTP_PORT_H
#define DCTP_PORT_H

#include <stdbool.h>
#include <stdint.h>

/* Firmware version reported to the host on CMD fw_version as
 * {"type":"NOTE","data":"fw_version=<DCTP_PORT_VERSION>"}; bump on
 * protocol/behaviour changes so the PC firmware library can tag builds. */
#define DCTP_PORT_VERSION "1.1.0"

/* 通信 watchdog：tuning 使能后，若上位机静默超过该时长（没有任何
 * GET/SET/CMD 报文续租），自动关闭 tuning.enabled 归零输出门控。
 * 这是 MCU 侧独立安全层——上位机崩溃/拔线/关闭窗口都不应让车辆继续
 * 按最后一次控制指令运行。单位：毫秒。
 *
 * 注意：enabled=false 后是否物理停车由集成方主循环决定——主循环必须
 * 在 enabled 为 false 时停止按 tuning.base_pwm 驱动电机；本适配层只
 * 负责把控制门控复位，不把上位机收尾当作唯一安全层。 */
#define DCTP_COMMAND_TIMEOUT_MS 2000u

typedef struct {
    bool enabled;
    float base_pwm;
    float kp;
    float kd;
} dctp_tuning_t;

typedef struct {
    uint8_t line_bits;
    float line_error;
    int32_t encoder_left_count;
    int32_t encoder_right_count;
    int32_t encoder_left_cps;
    int32_t encoder_right_cps;
    float motor_left_pwm;
    float motor_right_pwm;
} dctp_telemetry_t;

bool dctp_port_init(void);
void dctp_port_poll(uint32_t now_ms);
dctp_tuning_t dctp_port_get_tuning(void);
void dctp_port_set_enabled(bool enabled);
void dctp_port_set_telemetry(const dctp_telemetry_t *telemetry);
void dctp_port_send_note(const char *text);

#endif

