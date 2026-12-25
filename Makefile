# SPDX-License-Identifier: MPL-2.0
# Multi-target build for QNX 6.5 guest components (evo=armle-v7, nbt=x86)
# and host GPU compositor (build/host/nbt-sim-gpu).

TARGET          ?= evo
ifeq ($(TARGET),evo)
  QNX_CPU       ?= armle-v7
  VARIANT       ?= gcc_ntoarmv7le
  CROSS_PREFIX  ?= arm-unknown-nto-qnx6.5.0eabi-
else ifeq ($(TARGET),nbt)
  QNX_CPU       ?= x86
  VARIANT       ?= gcc_ntox86
  CROSS_PREFIX  ?= i486-pc-nto-qnx6.5.0-
else ifneq ($(TARGET),entrynav2)
  $(error Unsupported TARGET=$(TARGET); expected evo, nbt or entrynav2)
endif

QNX65_TOOLS       ?= $(HOME)/src/tools/qnx-6.5sp1-tools
BSP_DIR           ?= third_party/bsp-qnx65-qemu-virt-a15
UBOOT_DIR         ?= third_party/u-boot
# Any ARM compiler builds U-Boot; each distribution has its own.
comma := ,
UBOOT_CROSS       ?= $(firstword $(foreach p,arm-linux-gnueabihf- arm-linux-gnu- arm-none-eabi-,$(if $(shell command -v $(p)gcc),$(p))) arm-linux-gnueabihf-)
SDK_DIR           ?= third_party/sdk
GL_XML            ?= $(SDK_DIR)/third_party/OpenGL-Registry/xml/gl.xml
GL_GEN_DIR        ?= build/gl-stream
GL_INC_DIR        ?= build/gl-include
HOST_BUILD_DIR    ?= build/host
NBT_SIM_RAM_BYTES ?= 0x60000000
BUILD_DIR         ?= build/$(TARGET)

# Every target: the unit's services, the display server, and the QNX Screen,
# EGL and GLES 2 libraries (Evo's screen; NBT's SGX path, which
# nbt-runner links).
COMMON_BINS := \
	$(BUILD_DIR)/OnOffDSICommander \
	$(BUILD_DIR)/starter-ctl \
	$(BUILD_DIR)/ivshmem-probe \
	$(BUILD_DIR)/starter-sim \
	$(BUILD_DIR)/sim-screen \
	$(BUILD_DIR)/libscreen.so.1 \
	$(BUILD_DIR)/libGLESv2.so.1 \
	$(BUILD_DIR)/libEGL.so.1

HOST_BIN := $(HOST_BUILD_DIR)/nbt-sim-gpu

ifeq ($(TARGET),entrynav2)
  # Linux: its kernel and what goes onto the /nbt-sim disk (build/entrynav2/root).
  COMMON_BINS :=
  ROOT        := $(BUILD_DIR)/root
  TARGET_BINS := $(BUILD_DIR)/zImage $(ROOT)/bin/sim-screen $(ROOT)/lib/libEGL.so.1 $(ROOT)/lib/libGLESv2.so.2 \
                 $(ROOT)/lib/libpvr_wlegl.so $(ROOT)/lib/libwlxs-sim-output.so $(ROOT)/bin/gl-smoke \
                 $(ROOT)/lib/vmost/libsimcar.so $(ROOT)/bin/sim-most $(ROOT)/bin/sim-kombi $(ROOT)/bin/sim-sound $(ROOT)/bin/audio-smoke
else ifeq ($(TARGET),evo)
  # LayerManagerControl's stand-in and the GLES 2 smoke test (the unit compiles GLSL).
  # The libraries the unit's iDrive links that no dump of /opt holds (guest/evo/hmi).
  HMI_DIR     := $(BUILD_DIR)/hmi
  HMI_LIBS    := $(HMI_DIR)/libKD.so.1 $(HMI_DIR)/libheartbeat.so.3 $(HMI_DIR)/libdce.so.1 \
                 $(HMI_DIR)/libtilerusr.so.1 $(HMI_DIR)/libmemmgr.so.1 $(HMI_DIR)/libilmClient.gpp.so.1 \
                 $(HMI_DIR)/libhmitrace.so
  # The board's boot pieces, all built here: U-Boot, and the BSP's startup and serial driver.
  BOOT_FILES  := $(BUILD_DIR)/u-boot.bin $(BUILD_DIR)/startup-virt $(BUILD_DIR)/libstartup.a $(BUILD_DIR)/devc-serdebug
  TARGET_BINS := $(BOOT_FILES) $(BUILD_DIR)/pci-virt $(BUILD_DIR)/sim-lmc $(BUILD_DIR)/gl-smoke $(BUILD_DIR)/ilm-smoke $(BUILD_DIR)/sim-most $(BUILD_DIR)/sim-kombi $(BUILD_DIR)/sim-coding $(BUILD_DIR)/sim-rtc $(BUILD_DIR)/sim-ioamp $(BUILD_DIR)/audio-smoke $(HMI_LIBS)
else
  # WalControl's stand-in and the NVIDIA-style stack: OpenKODE windows, EGL lock surface;
  # the settings service iDrive gets its coding from.
  KD_DIR      := $(BUILD_DIR)/kd
  # What the unit's iDrive (HmiMain3D) links in their place, and its window library (guest/nbt/hmi).
  HMI_DIR     := $(BUILD_DIR)/hmi
  HMI_LIBS    := $(HMI_DIR)/libKD.so $(HMI_DIR)/libEGL.so $(HMI_DIR)/libGLESv2_CM.so $(HMI_DIR)/libwal_nvidia.so \
                 $(HMI_DIR)/libheartbeat.so.3 $(HMI_DIR)/libhmitrace.so $(addprefix $(HMI_DIR)/,libnvgpu.so libnvrmsys.so libnvsys.so libnvblt.so)
  TARGET_BINS := $(BUILD_DIR)/sim-wal $(BUILD_DIR)/sim-most $(BUILD_DIR)/sim-coding $(BUILD_DIR)/sim-syset $(BUILD_DIR)/audio-smoke $(KD_DIR)/libKD.so $(KD_DIR)/libEGL.so $(KD_DIR)/libGLESv2_CM.so $(HMI_LIBS)
endif

.PHONY: all host clean test FORCE

all: $(COMMON_BINS) $(TARGET_BINS) $(HOST_BIN)

host: $(HOST_BIN)

$(BUILD_DIR) $(GL_GEN_DIR) $(GL_INC_DIR) $(HOST_BUILD_DIR):
	mkdir -p $@

# Of the Makefile too: an older checkout's folder lacks the headers added since.
$(GL_INC_DIR)/.stamp: Makefile | $(GL_INC_DIR)
	mkdir -p $(GL_INC_DIR)/GLES2 $(GL_INC_DIR)/KHR $(GL_INC_DIR)/EGL
	cp /usr/include/EGL/egl.h /usr/include/EGL/eglplatform.h $(GL_INC_DIR)/EGL/
	cp /usr/include/GLES2/gl2.h /usr/include/GLES2/gl2platform.h $(GL_INC_DIR)/GLES2/
	cp /usr/include/KHR/khrplatform.h $(GL_INC_DIR)/KHR/
	touch $@

$(GL_GEN_DIR)/gl_commands.h $(GL_GEN_DIR)/gl_encode.c $(GL_GEN_DIR)/gl_decode.c $(GL_GEN_DIR)/gl_functions.h: $(SDK_DIR)/tools/gen_gl_stream.py $(SDK_DIR)/tools/glregistry.py $(GL_XML) | $(GL_GEN_DIR)
	python3 $(SDK_DIR)/tools/gen_gl_stream.py $(GL_XML) $(GL_GEN_DIR)

$(GL_GEN_DIR)/gles2_exports.c: tools/gen_gles2_exports.py $(SDK_DIR)/tools/gen_gl_stream.py $(SDK_DIR)/tools/glregistry.py $(GL_XML) | $(GL_GEN_DIR)
	python3 tools/gen_gles2_exports.py $(SDK_DIR)/tools $(GL_XML) $@

$(BUILD_DIR)/OnOffDSICommander: guest/common/onoff_commander.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/starter-ctl: guest/common/starter_ctl.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/ivshmem-probe: guest/common/ivshmem_probe.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/starter-sim: guest/common/starter_sim.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/sim-screen: guest/common/sim_screen_srv.c guest/common/sim_screen_core.c common/sim_gpu_proto.h | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -Icommon -o "$@" "$<"'

$(BUILD_DIR)/sim-lmc: guest/common/sim_lmc.c common/sim_gpu_proto.h | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -Icommon -o "$@" "$<"'

$(BUILD_DIR)/ilm-smoke: guest/evo/ilm_smoke.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -Icommon -o "$@" "$<"'

$(BUILD_DIR)/sim-most: guest/common/sim_most.c guest/common/car_model.h common/sim_conn_proto.h | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -Icommon -o "$@" "$<" -lsocket'

$(BUILD_DIR)/sim-kombi: guest/common/sim_kombi.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -o "$@" "$<" -lsocket'

$(BUILD_DIR)/sim-coding: guest/common/sim_coding.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra $(if $(filter nbt,$(TARGET)),-DSIM_NBT -Wl$(comma)-E) -o "$@" "$<"'

$(BUILD_DIR)/sim-syset: guest/nbt/sim_syset.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -Wl,-E -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/sim-ioamp: guest/evo/sim_ioamp.c common/sim_audio_proto.h common/sim_conn_proto.h common/sim_gpu_proto.h | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -Icommon -o "$@" "$<"'

$(BUILD_DIR)/audio-smoke: guest/common/audio_smoke.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -o "$@" "$<" -lm'

$(BUILD_DIR)/sim-rtc: guest/evo/sim_rtc.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/libscreen.so.1: guest/common/libscreen.c common/sim_gpu_proto.h | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -shared -fPIC -Wl,-soname,libscreen.so.1 -Icommon -o "$@" "$<"'

$(BUILD_DIR)/libGLESv2.so.1: guest/common/libglesv2.c guest/common/gles_shader_binary.c guest/common/gles_stats.c $(SDK_DIR)/guest/gl_stream.c $(GL_GEN_DIR)/gl_commands.h $(GL_GEN_DIR)/gl_encode.c $(GL_GEN_DIR)/gles2_exports.c $(GL_INC_DIR)/.stamp common/sim_gpu_proto.h | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -shared -fPIC -Wl,-soname,libGLESv2.so.1 -I$(GL_INC_DIR) -Icommon -I$(SDK_DIR)/include -I$(SDK_DIR)/guest -I$(GL_GEN_DIR) -o "$@" guest/common/libglesv2.c $(SDK_DIR)/guest/gl_stream.c'

$(BUILD_DIR)/libEGL.so.1: guest/common/libegl.c common/sim_gpu_proto.h $(BUILD_DIR)/libscreen.so.1 $(BUILD_DIR)/libGLESv2.so.1 | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && ln -sf libscreen.so.1 $(BUILD_DIR)/libscreen.so && ln -sf libGLESv2.so.1 $(BUILD_DIR)/libGLESv2.so && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -shared -fPIC -Wl,-soname,libEGL.so.1 -Icommon -L$(BUILD_DIR) -o "$@" "$<" -lscreen -lGLESv2'

$(BUILD_DIR)/gl-smoke: guest/common/gl_smoke.c $(GL_INC_DIR)/.stamp $(BUILD_DIR)/libscreen.so.1 $(BUILD_DIR)/libEGL.so.1 $(BUILD_DIR)/libGLESv2.so.1 | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && ln -sf libEGL.so.1 $(BUILD_DIR)/libEGL.so && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -I$(GL_INC_DIR) -Icommon -L$(BUILD_DIR) -o "$@" "$<" -lEGL -lGLESv2 -lscreen -lm'

$(HOST_BIN): host/gpu/sim_gpu.c host/gpu/gl_snapshot.c host/gpu/gl_snapshot.h host/gpu/gl_client.c host/gpu/gl_client.h $(SDK_DIR)/runner/gl_runner.c $(GL_GEN_DIR)/gl_commands.h $(GL_GEN_DIR)/gl_decode.c $(GL_GEN_DIR)/gl_functions.h common/sim_gpu_proto.h | $(HOST_BUILD_DIR)
	$(CC) -std=gnu99 -O2 -Wall -Wextra -D_GNU_SOURCE -Icommon -I$(SDK_DIR)/include -I$(SDK_DIR)/runner -I$(GL_GEN_DIR) $$(pkg-config --cflags egl glesv2 sdl2 zlib) -o "$@" host/gpu/sim_gpu.c host/gpu/gl_snapshot.c host/gpu/gl_client.c $(GL_GEN_DIR)/gl_decode.c $$(pkg-config --libs egl glesv2 sdl2 zlib) -lpthread -lm

ifeq ($(TARGET),evo)
QCC_HMI = bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -shared -fPIC

$(BUILD_DIR)/hmi:
	mkdir -p "$@"

$(BUILD_DIR)/hmi/libKD.so.1: guest/evo/hmi/libkd_main.c | $(BUILD_DIR)/hmi
	$(QCC_HMI) -Wl,-soname,libKD.so.1 -o "$@" "$<"'

$(BUILD_DIR)/hmi/libheartbeat.so.3: guest/common/libheartbeat.c | $(BUILD_DIR)/hmi
	$(QCC_HMI) -Wl,-soname,libheartbeat.so.3 -o "$@" "$<"'

# iDrive's trace and its failed lookups as text (sim-hmi preloads it).
$(BUILD_DIR)/hmi/libhmitrace.so: guest/common/libhmitrace.c | $(BUILD_DIR)/hmi
	$(QCC_HMI) -Wl,-soname,libhmitrace.so -o "$@" "$<"'

# The LayerManager client, in front of the unit's own (sim-hmi's path).
$(BUILD_DIR)/hmi/libilmClient.gpp.so.1: guest/evo/hmi/libilmclient.c common/sim_gpu_proto.h | $(BUILD_DIR)/hmi
	$(QCC_HMI) -Icommon -Wl,-soname,libilmClient.gpp.so.1 -o "$@" "$<"'

$(BUILD_DIR)/hmi/lib%.so.1: guest/evo/hmi/lib%.c | $(BUILD_DIR)/hmi
	$(QCC_HMI) -Wl,-soname,lib$*.so.1 -o "$@" "$<"'
endif

ifeq ($(TARGET),nbt)
QCC_NBT = bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -Wc,-std=gnu99 -O2 -Wall -Wextra -Icommon -Iguest/nbt

$(KD_DIR): | $(BUILD_DIR)
	mkdir -p $@

$(BUILD_DIR)/sim-wal: guest/nbt/sim_wal.c common/sim_gpu_proto.h | $(BUILD_DIR)
	$(QCC_NBT) -o "$@" "$<"'

$(KD_DIR)/libKD.so: guest/nbt/libkd.c guest/nbt/sim_kd.h common/sim_gpu_proto.h | $(KD_DIR)
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libKD.so -o "$@" "$<"'

$(KD_DIR)/libEGL.so: guest/nbt/libegl_kd.c guest/nbt/sim_kd.h common/sim_gpu_proto.h $(KD_DIR)/libKD.so | $(KD_DIR)
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libEGL.so -L$(KD_DIR) -o "$@" "$<" -lKD'

$(KD_DIR)/libGLESv2_CM.so: guest/nbt/libgles_cm.c $(KD_DIR)/libEGL.so | $(KD_DIR)
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libGLESv2_CM.so -L$(KD_DIR) -o "$@" "$<" -lEGL'

# For iDrive alone (sim-hmi puts the folder on its path): GLES 2 and EGL on the shared GL
# path, under the names NBT's iDrive asks for; QNX Screen is inside its libEGL.so. After the
# shared ones: qcc keeps its object beside the source.
$(HMI_DIR):
	mkdir -p "$@"

$(HMI_DIR)/libGLESv2_CM.so: guest/common/libglesv2.c guest/common/gles_shader_binary.c guest/common/gles_stats.c $(SDK_DIR)/guest/gl_stream.c $(GL_GEN_DIR)/gl_commands.h $(GL_GEN_DIR)/gl_encode.c $(GL_GEN_DIR)/gles2_exports.c $(GL_INC_DIR)/.stamp common/sim_gpu_proto.h | $(HMI_DIR) $(BUILD_DIR)/libGLESv2.so.1
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libGLESv2_CM.so -I$(GL_INC_DIR) -I$(SDK_DIR)/include -I$(SDK_DIR)/guest -I$(GL_GEN_DIR) -o "$@" guest/common/libglesv2.c $(SDK_DIR)/guest/gl_stream.c'

$(HMI_DIR)/libEGL.so: guest/common/libegl.c guest/common/libscreen.c common/sim_gpu_proto.h $(HMI_DIR)/libGLESv2_CM.so | $(BUILD_DIR)/libEGL.so.1
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libEGL.so -L$(HMI_DIR) -o "$@" guest/common/libegl.c guest/common/libscreen.c -lGLESv2_CM'

$(HMI_DIR)/libwal_nvidia.so: guest/nbt/hmi/libwal.c common/sim_gpu_proto.h $(HMI_DIR)/libEGL.so
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libwal_nvidia.so -L$(HMI_DIR) -o "$@" "$<" -lEGL'

$(HMI_DIR)/libKD.so: guest/nbt/hmi/libkd_launch.c | $(HMI_DIR)
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libKD.so -o "$@" "$<"'

$(HMI_DIR)/libheartbeat.so.3: guest/common/libheartbeat.c | $(HMI_DIR)
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libheartbeat.so.3 -o "$@" "$<"'

$(HMI_DIR)/libhmitrace.so: guest/common/libhmitrace.c | $(HMI_DIR)
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libhmitrace.so -o "$@" "$<"'

$(HMI_DIR)/libnv%.so: guest/nbt/hmi/libnv_empty.c | $(HMI_DIR)
	cp "$<" $(HMI_DIR)/libnv$*.c
	$(QCC_NBT) -shared -fPIC -Wl,-soname,libnv$*.so -o "$@" $(HMI_DIR)/libnv$*.c && rm $(HMI_DIR)/libnv$*.c'
endif

ifeq ($(TARGET),entrynav2)
DOWNLOADS ?= build/dl
$(BUILD_DIR)/zImage: $(wildcard guest/entrynav2/kernel/*) | $(BUILD_DIR)
	guest/entrynav2/kernel/build.sh "$(abspath $(DOWNLOADS))" "$(abspath build/entrynav2-kernel)" "$(abspath $@)" > build/kernel.log 2>&1 || { tail -30 build/kernel.log; exit 1; }

# The unit's programs' neighbours: any armhf compiler, against the unit's glibc 2.15.
GUEST_CROSS ?= $(firstword $(foreach p,arm-linux-gnueabihf- arm-linux-gnu-,$(if $(shell command -v $(p)gcc),$(p))) arm-linux-gnueabihf-)
SYSROOT     := build/entrynav2-sysroot
SYSROOT_LIB := $(SYSROOT)/usr/lib/arm-linux-gnueabihf
# A distribution's cross compiler looks at its own C library first: these come before it.
GUEST_CC     = $(GUEST_CROSS)gcc --sysroot=$(abspath $(SYSROOT)) -nostdinc -isystem $(shell $(GUEST_CROSS)gcc -print-file-name=include) \
               -isystem $(SYSROOT)/usr/include/arm-linux-gnueabihf -isystem $(SYSROOT)/usr/include \
               -B$(SYSROOT_LIB) -L$(SYSROOT_LIB) -L$(SYSROOT)/lib/arm-linux-gnueabihf -Wl,-rpath-link,$(SYSROOT)/lib/arm-linux-gnueabihf -march=armv7-a -mfpu=neon -mfloat-abi=hard \
               -std=gnu11 -O2 -Wall -Wextra -Wno-unused-result -static-libgcc -Icommon -Iguest/entrynav2
GUEST_LIB    = $(GUEST_CC) -shared -fPIC
SCREEN_H    := guest/entrynav2/screen_proto.h guest/entrynav2/screen_client.h common/sim_gpu_proto.h

$(SYSROOT)/.stamp: guest/entrynav2/sysroot.sh
	guest/entrynav2/sysroot.sh "$(abspath $(DOWNLOADS))" "$(abspath $(SYSROOT))"
	touch $@

$(ROOT)/bin $(ROOT)/lib $(ROOT)/lib/vmost:
	mkdir -p $@

$(ROOT)/bin/sim-screen: guest/entrynav2/sim_screen.c guest/entrynav2/window.h guest/common/sim_screen_core.c $(SCREEN_H) $(SYSROOT)/.stamp | $(ROOT)/bin
	$(GUEST_CC) -o $@ $< -lrt

$(ROOT)/lib/libGLESv2.so.2: guest/common/libglesv2.c guest/common/gles_shader_binary.c guest/common/gles_stats.c $(SDK_DIR)/guest/gl_stream.c $(GL_GEN_DIR)/gl_commands.h $(GL_GEN_DIR)/gl_encode.c $(GL_GEN_DIR)/gles2_exports.c $(GL_INC_DIR)/.stamp $(SYSROOT)/.stamp | $(ROOT)/lib
	$(GUEST_LIB) -Wl,-soname,libGLESv2.so.2 -I$(GL_INC_DIR) -I$(SDK_DIR)/include -I$(SDK_DIR)/guest -I$(GL_GEN_DIR) -o $@ $< $(SDK_DIR)/guest/gl_stream.c -lrt

# libwayland-client is the unit's: its names stay open here.
$(ROOT)/lib/libEGL.so.1: guest/common/libegl.c guest/entrynav2/egl_wayland.c guest/entrynav2/wl_egl_window.h $(SCREEN_H) $(ROOT)/lib/libGLESv2.so.2 $(SYSROOT)/.stamp
	$(GUEST_LIB) -Wl,-soname,libEGL.so.1 -Wl,--allow-shlib-undefined -I$(GL_INC_DIR) -o $@ guest/common/libegl.c guest/entrynav2/egl_wayland.c -L$(ROOT)/lib -l:libGLESv2.so.2 -lrt

$(ROOT)/lib/libpvr_wlegl.so: guest/entrynav2/wl_egl_window.c guest/entrynav2/wl_egl_window.h $(SYSROOT)/.stamp | $(ROOT)/lib
	$(GUEST_LIB) -Wl,-soname,libpvr_wlegl.so -o $@ $<

# The unit's own libraries, by name: there are no copies of them here to link with.
$(SYSROOT)/unit/.stamp: guest/entrynav2/unit-libs.sh $(SYSROOT)/.stamp
	guest/entrynav2/unit-libs.sh "$(GUEST_CROSS)" $(@D)
	touch $@

$(ROOT)/bin/gl-smoke: guest/entrynav2/gl_smoke.c $(ROOT)/lib/libEGL.so.1 $(ROOT)/lib/libpvr_wlegl.so $(SYSROOT)/unit/.stamp | $(ROOT)/bin
	$(GUEST_CC) -fPIC -I$(GL_INC_DIR) -Wl,--allow-shlib-undefined -o $@ $< -L$(ROOT)/lib -l:libEGL.so.1 -l:libGLESv2.so.2 -L$(SYSROOT)/unit -lwayland-client -lpvr_wlegl -lilmCommon -lilmClient -lilmControl -lrt

$(ROOT)/lib/libwlxs-sim-output.so: guest/entrynav2/winston_output.c guest/entrynav2/winston.h $(SCREEN_H) $(SYSROOT)/.stamp | $(ROOT)/lib
	$(GUEST_LIB) -fvisibility=hidden -o $@ $< -lrt

# vmostd has GLib loaded: its names stay open here.
$(ROOT)/lib/vmost/libsimcar.so: guest/entrynav2/sim_car.c guest/common/car_model.h $(SYSROOT)/.stamp | $(ROOT)/lib/vmost
	$(GUEST_LIB) -fvisibility=hidden -Iguest/common -o $@ $< -lrt

$(ROOT)/bin/sim-most: guest/entrynav2/sim_most_ctl.c $(SYSROOT)/.stamp | $(ROOT)/bin
	$(GUEST_CC) -o $@ $<

$(ROOT)/bin/sim-kombi: guest/common/sim_kombi.c $(SYSROOT)/.stamp | $(ROOT)/bin
	$(GUEST_CC) -o $@ $<

$(ROOT)/bin/sim-sound: guest/entrynav2/sim_sound.c guest/entrynav2/window.h common/sim_audio_proto.h common/sim_gpu_proto.h $(SYSROOT)/.stamp | $(ROOT)/bin
	$(GUEST_CC) -o $@ $<

$(ROOT)/bin/audio-smoke: guest/entrynav2/audio_smoke.c $(SYSROOT)/unit/.stamp | $(ROOT)/bin
	$(GUEST_CC) -Wl,--allow-shlib-undefined -o $@ $< -L$(SYSROOT)/unit -lasound -lm
endif

ifeq ($(TARGET),evo)
$(BUILD_DIR)/pci-virt: guest/evo/pci_virt.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BSP_DIR)/Makefile $(UBOOT_DIR)/Makefile:
	@echo "$(@D) is missing: git submodule update --init" >&2; exit 1

# Changes when the RAM size does (the startup tells the kernel how much there is).
$(BUILD_DIR)/bsp-ram: FORCE | $(BUILD_DIR)
	@echo $(NBT_SIM_RAM_BYTES) | cmp -s - $@ || echo $(NBT_SIM_RAM_BYTES) > $@

$(BUILD_DIR)/startup-virt $(BUILD_DIR)/libstartup.a $(BUILD_DIR)/devc-serdebug &: guest/evo/bsp/build.sh guest/evo/bsp/virt.patch guest/evo/bsp/qnx-ar $(BUILD_DIR)/bsp-ram $(BSP_DIR)/Makefile | $(BUILD_DIR)
	guest/evo/bsp/build.sh "$(QNX65_TOOLS)" "$(BSP_DIR)" "$(abspath build/bsp)" "$(BUILD_DIR)" $$(($(NBT_SIM_RAM_BYTES))) > build/bsp.log 2>&1 || { tail -30 build/bsp.log; exit 1; }

# U-Boot for QEMU's virt board: loads ifs.bin from the FAT drive (host/nbtsim/uboot.py).
$(BUILD_DIR)/u-boot.bin: $(UBOOT_DIR)/Makefile | $(BUILD_DIR)
	$(MAKE) -s -C $(UBOOT_DIR) O=$(abspath build/u-boot) CROSS_COMPILE=$(UBOOT_CROSS) qemu_arm_defconfig
	# Its host tools sign images, which nothing here uses: no OpenSSL or GnuTLS for them.
	$(UBOOT_DIR)/scripts/config --file build/u-boot/.config -d TOOLS_KWBIMAGE -d TOOLS_LIBCRYPTO -d TOOLS_MKEFICAPSULE
	$(MAKE) -s -C $(UBOOT_DIR) O=$(abspath build/u-boot) CROSS_COMPILE=$(UBOOT_CROSS) olddefconfig
	$(MAKE) -s -C $(UBOOT_DIR) O=$(abspath build/u-boot) CROSS_COMPILE=$(UBOOT_CROSS) u-boot.bin
	cp build/u-boot/u-boot.bin $@
endif

test:
	python3 -m unittest discover -s tests -p 'test_*.py'

clean:
	rm -rf build
