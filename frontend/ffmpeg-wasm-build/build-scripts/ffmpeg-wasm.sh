#!/bin/bash
# `-o <OUTPUT_FILE_NAME>` must be provided when using this build script.
# ex:
#     bash ffmpeg-wasm.sh -o ffmpeg.js

set -euo pipefail

EXPORT_NAME="createFFmpegCore"

# LDFLAGS is a space-separated list of flags (set in the Dockerfile as "-L$INSTALL_DIR/lib
# $LDFLAGS $CFLAGS $EXTRA_LDFLAGS"), so it needs splitting into an array — not quoting as one
# string — to splice into CONF_FLAGS as separate elements below.
read -ra LDFLAGS_ARR <<<"$LDFLAGS"

CONF_FLAGS=(
    -I.
    -I./src/fftools
    "-I$INSTALL_DIR/include"
    "-L$INSTALL_DIR/lib"
    -Llibavcodec
    -Llibavdevice
    -Llibavfilter
    -Llibavformat
    -Llibavutil
    -Llibswresample
    -Llibswscale
    -lavcodec
    -lavdevice
    -lavfilter
    -lavformat
    -lavutil
    -lswresample
    -lswscale
    -Wno-deprecated-declarations
    "${LDFLAGS_ARR[@]}"
    # The link was unoptimised (-O0), which keeps ASSERTIONS on; since emsdk 4 an assertion rejects
    # the mainScriptUrlOrBlob that @ffmpeg/ffmpeg passes ("not included in INCOMING_MODULE_JS_API"),
    # so every extraction failed at load. -O3 is what upstream ffmpeg.wasm links with.
    -O3
    -sENVIRONMENT=worker
    -sWASM_BIGINT                                                          # enable big int support
    -sUSE_SDL=2                                                            # use emscripten SDL2 lib port
    -sSTACK_SIZE=5MB                                                       # increase stack size to support libopus
    -sMODULARIZE                                                           # modularized to use as a library
    ${FFMPEG_MT:+ -sINITIAL_MEMORY=1024MB}                                 # ALLOW_MEMORY_GROWTH is not recommended when using threads, thus we use a large initial memory
    ${FFMPEG_MT:+ -sPTHREAD_POOL_SIZE=32}                                  # use 32 threads
    ${FFMPEG_ST:+ -sINITIAL_MEMORY=32MB -sALLOW_MEMORY_GROWTH}             # Use just enough memory as memory usage can grow
    -sEXPORT_NAME="$EXPORT_NAME"                                           # required in browser env, so that user can access this module from window object
    -sEXPORTED_FUNCTIONS="$(node src/bind/ffmpeg/export.js)"               # exported functions
    -sEXPORTED_RUNTIME_METHODS="$(node src/bind/ffmpeg/export-runtime.js)" # exported built-in functions
    -lworkerfs.js
    --pre-js src/bind/ffmpeg/bind.js # extra bindings, contains most of the ffmpeg.wasm javascript code
    # ffmpeg source code
    src/fftools/cmdutils.c
    src/fftools/ffmpeg.c
    src/fftools/ffmpeg_filter.c
    src/fftools/ffmpeg_hw.c
    src/fftools/ffmpeg_mux.c
    src/fftools/ffmpeg_opt.c
    src/fftools/opt_common.c
    src/fftools/ffprobe.c
)

emcc "${CONF_FLAGS[@]}" "$@"
