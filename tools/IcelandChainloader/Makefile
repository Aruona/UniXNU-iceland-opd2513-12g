CC       ?= clang
LD       ?= lld-link
TARGET   ?= aarch64-pc-windows-msvc

CFLAGS   := --target=$(TARGET) -ffreestanding -fno-stack-protector -fno-builtin \
            -mno-red-zone -fno-strict-aliasing -mgeneral-regs-only \
            -fshort-wchar -Os -Wall -Wextra -Werror
ASFLAGS  := --target=$(TARGET) -c
LDFLAGS  := /subsystem:efi_application /entry:efi_main /machine:arm64 \
            /nodefaultlib /filealign:512 /base:0x0 /opt:ref /opt:icf

OBJS     := IcelandChainloader.obj trampoline.obj

.PHONY: all clean

all: IcelandChainloader.efi

IcelandChainloader.obj: IcelandChainloader.c efi_minimal.h
	$(CC) $(CFLAGS) -c $< -o $@

trampoline.obj: trampoline.S
	$(CC) $(ASFLAGS) $< -o $@

IcelandChainloader.efi: $(OBJS)
	$(LD) $(LDFLAGS) /out:$@ $(OBJS)

clean:
	rm -f $(OBJS) IcelandChainloader.efi
