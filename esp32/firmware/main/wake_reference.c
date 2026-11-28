#include "wake_reference.h"
#include "esp_heap_caps.h"
#include <stdlib.h>
#include <string.h>

static int16_t *ring;
static size_t capacity;
static size_t write_index;
static size_t retained;
static uint64_t next_sample;
static bool have_next;

void tivoo_wake_reference_reset(void)
{
    write_index=0;
    retained=0;
    next_sample=0;
    have_next=false;
}

esp_err_t tivoo_wake_reference_init(size_t capacity_samples)
{
    if (!capacity_samples || capacity_samples>TIVOO_WAKE_REFERENCE_MAX_SAMPLES)
        return ESP_ERR_INVALID_ARG;
#ifdef ESP_PLATFORM
    int16_t *new_ring=heap_caps_malloc(capacity_samples*sizeof(int16_t),
        MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
#else
    int16_t *new_ring=malloc(capacity_samples*sizeof(int16_t));
#endif
    if (!new_ring) return ESP_ERR_NO_MEM;
    free(ring);
    ring=new_ring;
    capacity=capacity_samples;
    tivoo_wake_reference_reset();
    return ESP_OK;
}

bool tivoo_wake_reference_push(uint64_t first, const int16_t *pcm, size_t count)
{
    if (!ring || !pcm || !count || count>UINT64_MAX-first) return false;
    if (have_next && first!=next_sample) {
        tivoo_wake_reference_reset();
        return false;
    }

    const size_t input_count=count;
    const uint64_t end=first+input_count;
    if (input_count>=capacity) {
        memcpy(ring,pcm+(input_count-capacity),capacity*sizeof(int16_t));
        write_index=0;
        retained=capacity;
        next_sample=end;
        have_next=true;
        return true;
    }

    size_t first_copy=capacity-write_index;
    if (first_copy>input_count) first_copy=input_count;
    memcpy(ring+write_index,pcm,first_copy*sizeof(int16_t));
    const size_t second_copy=input_count-first_copy;
    if (second_copy)
        memcpy(ring,pcm+first_copy,second_copy*sizeof(int16_t));
    write_index=(write_index+input_count)%capacity;
    retained=retained+input_count>capacity ? capacity : retained+input_count;
    next_sample=end;
    have_next=true;
    return true;
}

bool tivoo_wake_reference_snapshot(uint64_t wake_fetch_first,
    uint32_t wake_word_length_samples, tivoo_wake_reference_snapshot_t *out)
{
    if (!ring || !have_next || !retained || !out || !out->pcm ||
        out->capacity_samples<retained) return false;
    const uint64_t start=next_sample-retained;
    if (wake_fetch_first<start || wake_fetch_first>=next_sample) return false;

    const size_t oldest=(write_index+capacity-retained)%capacity;
    size_t first_copy=capacity-oldest;
    if (first_copy>retained) first_copy=retained;
    memcpy(out->pcm,ring+oldest,first_copy*sizeof(int16_t));
    if (first_copy<retained)
        memcpy(out->pcm+first_copy,ring,(retained-first_copy)*sizeof(int16_t));

    out->sample_count=retained;
    out->reference_start_afe_sample=start;
    out->reference_end_afe_sample=next_sample;
    out->wake_event_offset_samples=(uint32_t)(wake_fetch_first-start);
    out->wake_word_length_samples=wake_word_length_samples;
    return true;
}
