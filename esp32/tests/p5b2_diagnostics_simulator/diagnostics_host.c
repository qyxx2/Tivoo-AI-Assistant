#include "diagnostics.h"
#include "network_listeners.h"

#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>

static atomic_uint stall_next_send;
static _Thread_local unsigned int pending_stall_polls;

ssize_t __real_send(int fd, const void *data, size_t size, int flags);
int __real_select(int nfds, fd_set *read, fd_set *write, fd_set *error,
    struct timeval *timeout);

ssize_t __wrap_send(int fd, const void *data, size_t size, int flags)
{
    if (pending_stall_polls == 0) {
        pending_stall_polls = atomic_exchange(&stall_next_send, 0);
    }
    if (pending_stall_polls != 0) {
        errno = EAGAIN;
        return -1;
    }
    return __real_send(fd, data, size, flags);
}

int __wrap_select(int nfds, fd_set *read, fd_set *write, fd_set *error,
    struct timeval *timeout)
{
    if (pending_stall_polls != 0 && read == NULL && write != NULL) {
        pending_stall_polls--;
        struct timeval pause = *timeout;
        return __real_select(0, NULL, NULL, NULL, &pause);
    }
    return __real_select(nfds, read, write, error, timeout);
}

static bool decode_hex(
    const char *text, uint8_t *output, size_t capacity, size_t *size)
{
    const size_t length = strlen(text);
    if ((length % 2U) != 0U || length / 2U > capacity) {
        return false;
    }
    for (size_t i = 0; i < length / 2U; i++) {
        char byte[3] = {text[i * 2U], text[i * 2U + 1U], '\0'};
        char *end = NULL;
        unsigned long value = strtoul(byte, &end, 16);
        if (end != byte + 2 || value > UINT8_MAX) {
            return false;
        }
        output[i] = (uint8_t)value;
    }
    *size = length / 2U;
    return true;
}

static void mic_capture_stop_handler(const char *session_id, const char *reason)
{
    (void)printf("mic_capture_stop %s %s\n", session_id, reason);
    (void)fflush(stdout);
}

static bool echo_message_handler(
    uint8_t type, const uint8_t *payload, size_t size)
{
    uint8_t response_type;
    switch (type) {
    case 0x03U:
        response_type = 0x04U;
        break;
    case 0x10U:
        response_type = 0x11U;
        break;
    case 0x25U:
        return tivoo_diagnostics_send_mic(tivoo_diagnostics_local_wake_generation(),TVIO_TYPE_COMMAND_GATE,payload,size);
    case 0x23U:
    case 0x30U:
    case 0x31U:
        response_type = 0x32U;
        break;
    default:
        response_type = type;
        break;
    }
    return tivoo_diagnostics_send_message(response_type, payload, size);
}

static int parse_port(const char *value, uint16_t *port)
{
    char *end = NULL;
    unsigned long parsed = strtoul(value, &end, 10);
    if (value[0] == '\0' || end == value || *end != '\0' || parsed == 0 ||
        parsed > UINT16_MAX) {
        return -1;
    }
    *port = (uint16_t)parsed;
    return 0;
}

static esp_log_level_t parse_level(const char *level)
{
    if (strcmp(level, "DEBUG") == 0) {
        return ESP_LOG_DEBUG;
    }
    if (strcmp(level, "WARNING") == 0 || strcmp(level, "WARN") == 0) {
        return ESP_LOG_WARN;
    }
    if (strcmp(level, "ERROR") == 0) {
        return ESP_LOG_ERROR;
    }
    return ESP_LOG_INFO;
}

int main(int argc, char **argv)
{
    uint16_t control_port;
    uint16_t diagnostic_port;
    if (argc != 3 || parse_port(argv[1], &control_port) != 0 ||
        parse_port(argv[2], &diagnostic_port) != 0) {
        return EXIT_FAILURE;
    }

    tivoo_diagnostics_set_message_handler(echo_message_handler);
    tivoo_diagnostics_set_mic_capture_stop_handler(mic_capture_stop_handler);
    if (tivoo_diagnostics_start() != ESP_OK) {
        return EXIT_FAILURE;
    }
    if (network_listeners_start(control_port, diagnostic_port) != ESP_OK) {
        tivoo_diagnostics_stop();
        return EXIT_FAILURE;
    }

    uint32_t saved_epoch = 0;
    char line[10240];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        char *save = NULL;
        char *command = strtok_r(line, " \t\r\n", &save);
        if (command == NULL) {
            continue;
        }
        if (strcmp(command, "local_wake_on") == 0) {
            tivoo_diagnostics_enable_local_wake();
        } else if (strcmp(command, "remember_epoch") == 0) {
            saved_epoch = tivoo_diagnostics_mic_generation();
        } else if (strcmp(command, "invalidate_saved_epoch") == 0) {
            tivoo_diagnostics_invalidate_mic(saved_epoch);
        } else if (strcmp(command, "local_wake_cycle") == 0) {
            tivoo_diagnostics_set_local_wake_available(false);
            tivoo_diagnostics_set_local_wake_available(true);
        } else if (strcmp(command, "local_wake_off") == 0) {
            tivoo_diagnostics_set_local_wake_available(false);
        } else if (strcmp(command, "up") == 0) {
            network_listeners_set_ip_available(true);
        } else if (strcmp(command, "down") == 0) {
            network_listeners_set_ip_available(false);
        } else if (strcmp(command, "log") == 0) {
            char *level = strtok_r(NULL, " \t\r\n", &save);
            char *module = strtok_r(NULL, " \t\r\n", &save);
            char *message = save;
            if (level != NULL && module != NULL && message != NULL) {
                while (*message == ' ' || *message == '\t') {
                    message++;
                }
                message[strcspn(message, "\r\n")] = '\0';
                tivoo_log_write(parse_level(level), module, "%s", message);
            }
        } else if (strcmp(command, "error") == 0) {
            char *code = strtok_r(NULL, " \t\r\n", &save);
            char *module = strtok_r(NULL, " \t\r\n", &save);
            char *message = save;
            if (code != NULL && module != NULL && message != NULL) {
                while (*message == ' ' || *message == '\t') {
                    message++;
                }
                message[strcspn(message, "\r\n")] = '\0';
                tivoo_report_error(code, module, message);
            }
        } else if (strcmp(command, "send") == 0) {
            char *type_value = strtok_r(NULL, " \t\r\n", &save);
            char *hex_payload = strtok_r(NULL, " \t\r\n", &save);
            if (type_value != NULL && hex_payload != NULL) {
                const unsigned long type = strtoul(type_value, NULL, 0);
                uint8_t payload[4096];
                size_t payload_size = 0U;
                if (type <= UINT8_MAX &&
                    decode_hex(hex_payload, payload, sizeof(payload), &payload_size)) {
                    (void)tivoo_diagnostics_send_message(
                        (uint8_t)type, payload, payload_size);
                }
            }
        } else if (strcmp(command, "burst") == 0) {
            char *count_value = strtok_r(NULL, " \t\r\n", &save);
            unsigned long count =
                count_value == NULL ? 0 : strtoul(count_value, NULL, 10);
            for (unsigned long i = 0; i < count; i++) {
                char message[32];
                (void)snprintf(message, sizeof(message), "burst-%03lu", i);
                tivoo_log_write(ESP_LOG_INFO, "host_test", "%s", message);
            }
        } else if (strcmp(command, "background") == 0) {
            char *hex_payload = strtok_r(NULL, " \t\r\n", &save);
            uint8_t payload[4096];
            size_t payload_size = 0U;
            const bool ok =
                hex_payload != NULL &&
                decode_hex(hex_payload, payload, sizeof(payload), &payload_size) &&
                tivoo_diagnostics_send_mic_background(
                    tivoo_diagnostics_local_wake_generation(),
                    TVIO_TYPE_WAKE_REFERENCE,
                    payload,
                    payload_size);
            (void)printf("background %d\n", ok ? 1 : 0);
            (void)fflush(stdout);
        } else if (strcmp(command, "burst_start") == 0) {
            char *count_value = strtok_r(NULL, " \t\r\n", &save);
            const unsigned long count =
                count_value == NULL ? 0 : strtoul(count_value, NULL, 10);
            unsigned long accepted = 0;
            const char payload[] = "{}";
            for (unsigned long i = 0; i < count; i++) {
                if (tivoo_diagnostics_send_mic(
                        tivoo_diagnostics_local_wake_generation(),
                        TVIO_TYPE_MIC_SESSION_START,
                        payload,
                        sizeof(payload) - 1U)) {
                    accepted++;
                }
            }
            (void)printf("burst_start %lu\n", accepted);
            (void)fflush(stdout);
        } else if (strcmp(command, "mic") == 0) {
            const uint8_t payload[] = {1, 0, 2, 0};
            const bool ok = tivoo_diagnostics_send_mic(
                tivoo_diagnostics_local_wake_generation(),
                TVIO_TYPE_MIC_PCM,
                payload,
                sizeof(payload));
            (void)printf("mic %d\n", ok ? 1 : 0);
            (void)fflush(stdout);
        } else if (strcmp(command, "mic_stop_off") == 0) {
            tivoo_diagnostics_set_mic_capture_stop_handler(NULL);
        } else if (strcmp(command, "stall_send") == 0) {
            char *polls = strtok_r(NULL, " \t\r\n", &save);
            if (polls != NULL) {
                atomic_store(&stall_next_send, (unsigned int)strtoul(polls, NULL, 10));
            }
        } else if (strcmp(command, "fail_after") == 0) {
            char *size_value = strtok_r(NULL, " \t\r\n", &save);
            if (size_value != NULL) {
                tivoo_diagnostics_host_fail_next_send_after(
                    (size_t)strtoul(size_value, NULL, 10));
            }
        } else if (strcmp(command, "exit") == 0) {
            break;
        }
    }

    network_listeners_stop();
    tivoo_diagnostics_stop();
    return EXIT_SUCCESS;
}
