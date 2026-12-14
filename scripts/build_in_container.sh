#!/bin/sh
# Compile one engine inside the build image.  The kit starts it (./kit build); it is not meant to be run by hand.
#   /src     the source tree of the release, read-only
#   /work    this geometry's build folder (kept, so the next build compiles only what changed)
#   /vision  the picture reader's build folder (one for all geometries)
# It writes /work/engine: strata, strata-vision, the CUDA libraries they load, BUILD.json, SHA256SUMS.
# The cmake options are those of upstream's own container build (tools/docker/Dockerfile.src), for one card type
# and one model shape.  They are the options of every engine measured in rounds 8 to 14, plus an $ORIGIN run path.
set -eu
GEOMETRY="${GEOMETRY:?}"
ARCHS="${ARCHS:-86}"
JOBS="${JOBS:-8}"
CUDA_LIB="${CUDA_LIB:-/usr/local/cuda/lib64}"

miss=""
for t in cmake ninja g++ nvcc python3 sha256sum ldd; do command -v "$t" >/dev/null 2>&1 || miss="$miss $t"; done
[ -z "$miss" ] || { echo "the build image lacks:$miss"; exit 1; }

real=""; for a in $(echo "$ARCHS" | tr ';,' '  '); do real="$real;${a}-real"; done; real=${real#;}
last=$(echo "$ARCHS" | tr ';,' '  ' | awk '{print $NF}')
sm60=OFF; for a in $(echo "$ARCHS" | tr ';,' '  '); do if [ "$a" -lt 75 ]; then sm60=ON; fi; done
ver=$(sed -n 's/^[[:space:]]*project([^)]*VERSION[[:space:]]*\([0-9][0-9.]*\).*/\1/p' /src/engine/CMakeLists.txt | head -1)
cuda=$(nvcc --version | sed -n 's/.*release \([0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' | head -1)
echo "=== engine $ver, geometry $GEOMETRY, sm_$ARCHS, CUDA $cuda, $JOBS jobs, $(cmake --version | sed -n 1p), g++ $(g++ -dumpfullversion)"

cmake -G Ninja -S /src/engine -B /work/build -DCMAKE_BUILD_TYPE=Release \
    -DSTRATA_ENABLE_CUDA=ON -DSTRATA_BUILD_TESTS=OFF -DSTRATA_EXPERIMENTAL_SM60=$sm60 \
    -DSTRATA_NATIVE_EXPERTS=ON -DSTRATA_PORTABLE=ON -DSTRATA_Q6K_EXPERTS=ON -DSTRATA_BUILD_HY4_FLASH=ON \
    -DSTRATA_GEOMETRY="$GEOMETRY" \
    -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON -DCMAKE_SKIP_BUILD_RPATH=OFF '-DCMAKE_INSTALL_RPATH=$ORIGIN' \
    "-DCMAKE_CUDA_ARCHITECTURES=${real};${last}-virtual"
targets=strata
if [ -f /src/tools/packaging/engine_targets.sh ]; then
    . /src/tools/packaging/engine_targets.sh
    targets=$(engine_targets cmake /work/build)
fi
cmake --build /work/build --target $targets -j "$JOBS"

vision=no
if [ -f /src/terminal/tools/vision/CMakeLists.txt ]; then
    cmake -G Ninja -S /src/terminal/tools/vision -B /vision -DCMAKE_BUILD_TYPE=Release \
        -DSTRATA_VISION_CUDA=ON -DSTRATA_PORTABLE=ON "-DCMAKE_CUDA_ARCHITECTURES=${real};${last}-virtual"
    cmake --build /vision --target strata-vision -j "$JOBS"
    vision=yes
fi

P=/work/engine.part
rm -rf "$P" /work/engine
mkdir -p "$P"
cp /work/build/strata "$P/"
[ -f /work/build/libstrata_kq.so ] && cp /work/build/libstrata_kq.so "$P/" || true
[ "$vision" = yes ] && cp /vision/bin/strata-vision "$P/"
python3 /src/tools/packaging/collect_libs.py --binary /work/build/strata --search "$CUDA_LIB" --out "$P" --also 'libcublasLt.so*'
if [ "$vision" = yes ]; then
    python3 /src/tools/packaging/collect_libs.py --binary /vision/bin/strata-vision --search "$CUDA_LIB" --out "$P" --also 'libcublasLt.so*'
fi

said="$(LD_LIBRARY_PATH="$P" "$P/strata" --version 2>&1 | sed -n 1p)"
[ "$said" = "strata $ver" ] || { echo "the new engine does not start: $said"; exit 1; }
for b in strata strata-vision; do
    [ -f "$P/$b" ] || continue
    if LD_LIBRARY_PATH="$P" ldd "$P/$b" | grep "not found"; then echo "$b needs a library that is not in its folder"; exit 1; fi
done
cat > "$P/BUILD.json" <<EOF
{
 "version": "$ver",
 "geometry": "$GEOMETRY",
 "archs": "$ARCHS",
 "cuda": "$cuda",
 "vision": "$vision",
 "portable": true,
 "compiler": "g++ $(g++ -dumpfullversion)",
 "cmake": "$(cmake --version | sed -n 's/cmake version //p')"
}
EOF
(cd "$P" && rm -f SHA256SUMS && sha256sum $(ls | grep -v '^SHA256SUMS$') > SHA256SUMS)
mv "$P" /work/engine
echo "BUILD-OK version=$ver geometry=$GEOMETRY cuda=$cuda archs=$ARCHS vision=$vision"
