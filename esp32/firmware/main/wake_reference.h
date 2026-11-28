#pragma once

#include "esp_err.h"
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TIVOO_WAKE_REFERENCE_MAX_SAMPLES 32000U

typedef struct {
    int16_t *pcm;
    size_t capacity_samples;
    size_t sample_count;
    uint64_t reference_start_afe_sample;
    uint64_t reference_end_afe_sample;
    uint32_t wake_event_offset_samples;
    uint32_t wake_word_length_samples;
} tivoo_wake_reference_snapshot_t;

esp_err_t tivoo_wake_reference_init(size_t capacity_samples);
bool tivoo_wake_reference_push(uint64_t first, const int16_t *pcm, size_t count);
void tivoo_wake_reference_reset(void);
bool tivoo_wake_reference_snapshot(uint64_t wake_fetch_first,
    uint32_t wake_word_length_samples, tivoo_wake_reference_snapshot_t *out);
