# Linux sources from FlyGoat/RyzenAdj v0.19.0, ea71739b4a3e1a0a624dfd1c9c268a31cb2a4182.
OUT ?= .
SRC = ryzenadj/lib
TRANSPORT = $(SRC)/cpuid.c $(SRC)/nb_smu_ops.c $(wildcard $(SRC)/linux/*.c)
HEADERS = $(wildcard $(SRC)/*.h $(SRC)/linux/*.h)
CPPFLAGS += -DNDEBUG -D_LIBRYZENADJ_INTERNAL -I$(SRC)
CFLAGS ?= -O2
LDLIBS += -lpci -lm

all: $(OUT)/read-co $(OUT)/ryzenadj-cli

$(OUT)/read-co: read_canglong_co.c $(TRANSPORT) $(HEADERS)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(filter %.c,$^) $(LDFLAGS) $(LDLIBS) -o $@

$(OUT)/ryzenadj-cli: ryzenadj/main.c ryzenadj/argparse.c $(SRC)/api.c $(TRANSPORT) $(HEADERS) ryzenadj/argparse.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(filter %.c,$^) $(LDFLAGS) $(LDLIBS) -o $@
