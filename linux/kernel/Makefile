obj-m += mechrevo_canglong16x.o

KDIR ?= /lib/modules/$(shell uname -r)/build
LLVM ?= 1
KBUILD_EXTRA_WARN ?= 1

.PHONY: all clean

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) LLVM=$(LLVM) W=$(KBUILD_EXTRA_WARN) modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) LLVM=$(LLVM) clean
