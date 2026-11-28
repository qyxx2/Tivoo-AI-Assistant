import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "esp32/firmware/main"


def test_wake_reference_ring_is_bounded_contiguous_and_psram_backed(tmp_path):
    (tmp_path / "esp_err.h").write_text(
        "#pragma once\n"
        "typedef int esp_err_t;\n"
        "#define ESP_OK 0\n"
        "#define ESP_ERR_INVALID_ARG -1\n"
        "#define ESP_ERR_NO_MEM -2\n"
    )
    (tmp_path / "esp_heap_caps.h").write_text(
        "#pragma once\n"
        "#include <stddef.h>\n"
        "#define MALLOC_CAP_SPIRAM 4U\n"
        "#define MALLOC_CAP_8BIT 8U\n"
        "void *heap_caps_malloc(size_t, unsigned);\n"
    )
    exe = tmp_path / "wake_reference"
    subprocess.run(
        [
            "cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-DESP_PLATFORM",
            "-I", str(tmp_path), "-I", str(MAIN),
            str(Path(__file__).with_name("wake_reference_host.c")),
            str(MAIN / "wake_reference.c"), "-o", str(exe),
        ],
        check=True,
    )
    subprocess.run([str(exe)], check=True)
