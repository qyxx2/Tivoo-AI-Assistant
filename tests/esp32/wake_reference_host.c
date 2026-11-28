#include "wake_reference.h"
#include "esp_heap_caps.h"
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>

unsigned test_heap_caps;
void *heap_caps_malloc(size_t size, unsigned caps)
{
    test_heap_caps = caps;
    return malloc(size);
}

static int16_t snapshot_pcm[TIVOO_WAKE_REFERENCE_MAX_SAMPLES];
static tivoo_wake_reference_snapshot_t snapshot = {
    .pcm = snapshot_pcm,
    .capacity_samples = TIVOO_WAKE_REFERENCE_MAX_SAMPLES,
};

static void fill(int16_t *pcm, size_t count, int16_t first)
{
    for (size_t i = 0; i < count; ++i) pcm[i] = (int16_t)(first + (int16_t)i);
}

int main(void)
{
    assert(tivoo_wake_reference_init(TIVOO_WAKE_REFERENCE_MAX_SAMPLES + 1) == ESP_ERR_INVALID_ARG);
    assert(tivoo_wake_reference_init(8) == ESP_OK);
    assert(test_heap_caps == (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));

    int16_t a[5], b[5];
    fill(a, 5, 100);
    fill(b, 5, 105);
    assert(tivoo_wake_reference_push(100, a, 5));
    assert(tivoo_wake_reference_push(105, b, 5));
    assert(tivoo_wake_reference_snapshot(108, 321, &snapshot));
    assert(snapshot.sample_count == 8);
    assert(snapshot.reference_start_afe_sample == 102);
    assert(snapshot.reference_end_afe_sample == 110);
    assert(snapshot.wake_event_offset_samples == 6);
    assert(snapshot.wake_word_length_samples == 321);
    for (size_t i = 0; i < snapshot.sample_count; ++i)
        assert(snapshot.pcm[i] == (int16_t)(102 + i));

    tivoo_wake_reference_reset();
    int16_t frame[8];
    fill(frame, 8, 0);
    assert(tivoo_wake_reference_push(0, frame, 8));
    fill(frame, 8, 8);
    assert(tivoo_wake_reference_push(8, frame, 8));
    assert(tivoo_wake_reference_snapshot(8, 2400, &snapshot));
    assert(snapshot.sample_count == 8);
    assert(snapshot.reference_start_afe_sample == 8);
    assert(snapshot.reference_end_afe_sample == 16);
    assert(snapshot.wake_event_offset_samples == 0);
    assert(snapshot.wake_word_length_samples == 2400);

    tivoo_wake_reference_reset();
    int16_t c[4] = {1, 2, 3, 4};
    assert(tivoo_wake_reference_push(1000, c, 4));
    assert(!tivoo_wake_reference_push(2000, c, 4));
    assert(!tivoo_wake_reference_snapshot(1000, 10, &snapshot));
    assert(tivoo_wake_reference_push(3000, c, 4));
    assert(tivoo_wake_reference_snapshot(3000, 10, &snapshot));
    assert(snapshot.reference_start_afe_sample == 3000);
    assert(snapshot.reference_end_afe_sample == 3004);

    tivoo_wake_reference_reset();
    assert(!tivoo_wake_reference_snapshot(0, 1, &snapshot));

    static int16_t large[20000];
    assert(tivoo_wake_reference_init(TIVOO_WAKE_REFERENCE_MAX_SAMPLES) == ESP_OK);
    fill(large, 20000, 0);
    assert(tivoo_wake_reference_push(0, large, 20000));
    fill(large, 20000, 20000);
    assert(tivoo_wake_reference_push(20000, large, 20000));
    assert(tivoo_wake_reference_snapshot(39840, 1800, &snapshot));
    assert(snapshot.sample_count == TIVOO_WAKE_REFERENCE_MAX_SAMPLES);
    assert(snapshot.reference_start_afe_sample == 8000);
    assert(snapshot.reference_end_afe_sample == 40000);
    assert(snapshot.wake_event_offset_samples == 31840);
    for (size_t i = 0; i < snapshot.sample_count; ++i)
        assert(snapshot.pcm[i] == (int16_t)(8000 + i));
    return 0;
}
