# SPDX-License-Identifier: MPL-2.0
# Multi-target build for QNX 6.5 guest components (evo=armle-v7, nbt=x86).

TARGET          ?= evo
ifeq ($(TARGET),evo)
  QNX_CPU       ?= armle-v7
  VARIANT       ?= gcc_ntoarmv7le
  CROSS_PREFIX  ?= arm-unknown-nto-qnx6.5.0eabi-
else ifeq ($(TARGET),nbt)
  QNX_CPU       ?= x86
  VARIANT       ?= gcc_ntox86
  CROSS_PREFIX  ?= i486-pc-nto-qnx6.5.0-
else
  $(error Unsupported TARGET=$(TARGET); expected evo or nbt)
endif

QNX65_TOOLS     ?= $(HOME)/src/tools/qnx-6.5sp1-tools
QNX65_QEMU_DIR  ?= $(HOME)/src/reverse/Supra-iDrive6-Android-Auto/.qnx650/linux-toolchain-src/tests/qemu
NBT_SIM_RAM_BYTES ?= 0x60000000
BUILD_DIR       ?= build/$(TARGET)

COMMON_BINS := \
	$(BUILD_DIR)/OnOffDSICommander \
	$(BUILD_DIR)/starter-ctl \
	$(BUILD_DIR)/ivshmem-probe \
	$(BUILD_DIR)/starter-sim

ifeq ($(TARGET),evo)
  TARGET_BINS := $(BUILD_DIR)/pci-virt $(BUILD_DIR)/startup-virt
else
  TARGET_BINS :=
endif

.PHONY: all clean test

all: $(COMMON_BINS) $(TARGET_BINS)

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

$(BUILD_DIR)/OnOffDSICommander: guest/common/onoff_commander.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/starter-ctl: guest/common/starter_ctl.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/ivshmem-probe: guest/common/ivshmem_probe.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/starter-sim: guest/common/starter_sim.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

ifeq ($(TARGET),evo)
$(BUILD_DIR)/pci-virt: guest/evo/pci_virt.c | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && qcc -V$(VARIANT) -O2 -Wall -Wextra -o "$@" "$<"'

$(BUILD_DIR)/startup-virt: $(QNX65_QEMU_DIR)/startup-virt guest/evo/patch_startup_ram.py | $(BUILD_DIR)
	bash -c '. "$(QNX65_TOOLS)/env.sh" && python3 guest/evo/patch_startup_ram.py --src "$<" --dst "$@" --ram-bytes $(NBT_SIM_RAM_BYTES) --readelf $(CROSS_PREFIX)readelf --objdump $(CROSS_PREFIX)objdump'
endif

test:
	python3 -m unittest discover -s tests -p 'test_*.py'

clean:
	rm -rf build
