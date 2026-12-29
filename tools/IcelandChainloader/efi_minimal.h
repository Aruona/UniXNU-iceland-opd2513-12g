#ifndef ICELAND_EFI_MINIMAL_H
#define ICELAND_EFI_MINIMAL_H

#include <stddef.h>
#include <stdint.h>

typedef uint8_t   UINT8;
typedef uint16_t  UINT16;
typedef uint32_t  UINT32;
typedef uint64_t  UINT64;
typedef uint64_t  UINTN;
typedef int64_t   INTN;
typedef uint8_t   BOOLEAN;
typedef uint16_t  CHAR16;
typedef void      VOID;
typedef void     *EFI_HANDLE;
typedef void     *EFI_EVENT;
typedef UINT64    EFI_STATUS;
typedef UINT64    EFI_PHYSICAL_ADDRESS;
typedef UINT64    EFI_VIRTUAL_ADDRESS;

#define EFIAPI
#define IN
#define OUT
#define OPTIONAL
#define CONST const
#define TRUE  1
#define FALSE 0

#define EFI_ERROR_BIT             (1ULL << 63)
#define EFI_SUCCESS               0ULL
#define EFI_ABORTED               (EFI_ERROR_BIT | 21ULL)
#define EFI_NOT_FOUND             (EFI_ERROR_BIT | 14ULL)
#define EFI_BUFFER_TOO_SMALL      (EFI_ERROR_BIT | 5ULL)
#define EFI_INVALID_PARAMETER     (EFI_ERROR_BIT | 2ULL)
#define EFI_LOAD_ERROR            (EFI_ERROR_BIT | 1ULL)
#define EFI_ERROR(s)              (((UINT64)(s) & EFI_ERROR_BIT) != 0)

typedef struct {
    UINT32 Data1;
    UINT16 Data2;
    UINT16 Data3;
    UINT8  Data4[8];
} EFI_GUID;

typedef struct {
    UINT64 Signature;
    UINT32 Revision;
    UINT32 HeaderSize;
    UINT32 CRC32;
    UINT32 Reserved;
} EFI_TABLE_HEADER;

typedef struct {
    UINT16 ScanCode;
    CHAR16 UnicodeChar;
} EFI_INPUT_KEY;

typedef struct EFI_SIMPLE_TEXT_INPUT_PROTOCOL EFI_SIMPLE_TEXT_INPUT_PROTOCOL;
struct EFI_SIMPLE_TEXT_INPUT_PROTOCOL {
    EFI_STATUS (EFIAPI *Reset)(IN EFI_SIMPLE_TEXT_INPUT_PROTOCOL *This, IN BOOLEAN ExtendedVerification);
    EFI_STATUS (EFIAPI *ReadKeyStroke)(IN EFI_SIMPLE_TEXT_INPUT_PROTOCOL *This, OUT EFI_INPUT_KEY *Key);
    EFI_EVENT  WaitForKey;
};

typedef struct EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL;
struct EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL {
    EFI_STATUS (EFIAPI *Reset)(IN EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, IN BOOLEAN ExtendedVerification);
    EFI_STATUS (EFIAPI *OutputString)(IN EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, IN CHAR16 *String);
    EFI_STATUS (EFIAPI *TestString)(IN EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, IN CHAR16 *String);
    VOID       *QueryMode;
    VOID       *SetMode;
    EFI_STATUS (EFIAPI *SetAttribute)(IN EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, IN UINTN Attribute);
    EFI_STATUS (EFIAPI *ClearScreen)(IN EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This);
    VOID       *SetCursorPosition;
    VOID       *EnableCursor;
    VOID       *Mode;
};

typedef enum {
    AllocateAnyPages = 0,
    AllocateMaxAddress = 1,
    AllocateAddress = 2
} EFI_ALLOCATE_TYPE;

typedef enum {
    EfiReservedMemoryType = 0,
    EfiLoaderCode = 1,
    EfiLoaderData = 2,
    EfiBootServicesCode = 3,
    EfiBootServicesData = 4,
    EfiRuntimeServicesCode = 5,
    EfiRuntimeServicesData = 6,
    EfiConventionalMemory = 7,
    EfiUnusableMemory = 8,
    EfiACPIReclaimMemory = 9,
    EfiACPIMemoryNVS = 10,
    EfiMemoryMappedIO = 11,
    EfiMemoryMappedIOPortSpace = 12,
    EfiPalCode = 13,
    EfiPersistentMemory = 14
} EFI_MEMORY_TYPE;

typedef enum {
    AllHandles = 0,
    ByRegisterNotify = 1,
    ByProtocol = 2
} EFI_LOCATE_SEARCH_TYPE;

typedef struct {
    UINT32               Type;
    UINT32               Pad;
    EFI_PHYSICAL_ADDRESS PhysicalStart;
    EFI_VIRTUAL_ADDRESS  VirtualStart;
    UINT64               NumberOfPages;
    UINT64               Attribute;
} EFI_MEMORY_DESCRIPTOR;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    VOID *RaiseTPL;
    VOID *RestoreTPL;
    EFI_STATUS (EFIAPI *AllocatePages)(IN EFI_ALLOCATE_TYPE Type, IN EFI_MEMORY_TYPE MemoryType, IN UINTN Pages, IN OUT EFI_PHYSICAL_ADDRESS *Memory);
    EFI_STATUS (EFIAPI *FreePages)(IN EFI_PHYSICAL_ADDRESS Memory, IN UINTN Pages);
    EFI_STATUS (EFIAPI *GetMemoryMap)(IN OUT UINTN *MemoryMapSize, OUT EFI_MEMORY_DESCRIPTOR *MemoryMap, OUT UINTN *MapKey, OUT UINTN *DescriptorSize, OUT UINT32 *DescriptorVersion);
    EFI_STATUS (EFIAPI *AllocatePool)(IN EFI_MEMORY_TYPE PoolType, IN UINTN Size, OUT VOID **Buffer);
    EFI_STATUS (EFIAPI *FreePool)(IN VOID *Buffer);
    VOID *CreateEvent;
    VOID *SetTimer;
    VOID *WaitForEvent;
    VOID *SignalEvent;
    VOID *CloseEvent;
    VOID *CheckEvent;
    VOID *InstallProtocolInterface;
    VOID *ReinstallProtocolInterface;
    VOID *UninstallProtocolInterface;
    EFI_STATUS (EFIAPI *HandleProtocol)(IN EFI_HANDLE Handle, IN EFI_GUID *Protocol, OUT VOID **Interface);
    VOID *Reserved;
    VOID *RegisterProtocolNotify;
    EFI_STATUS (EFIAPI *LocateHandle)(IN EFI_LOCATE_SEARCH_TYPE SearchType, IN EFI_GUID *Protocol OPTIONAL, IN VOID *SearchKey OPTIONAL, IN OUT UINTN *BufferSize, OUT EFI_HANDLE *Buffer);
    VOID *LocateDevicePath;
    VOID *InstallConfigurationTable;
    VOID *LoadImage;
    VOID *StartImage;
    VOID *Exit;
    VOID *UnloadImage;
    EFI_STATUS (EFIAPI *ExitBootServices)(IN EFI_HANDLE ImageHandle, IN UINTN MapKey);
    VOID *GetNextMonotonicCount;
    EFI_STATUS (EFIAPI *Stall)(IN UINTN Microseconds);
    EFI_STATUS (EFIAPI *SetWatchdogTimer)(IN UINTN Timeout, IN UINT64 WatchdogCode, IN UINTN DataSize, IN CHAR16 *WatchdogData OPTIONAL);
    VOID *ConnectController;
    VOID *DisconnectController;
    VOID *OpenProtocol;
    VOID *CloseProtocol;
    VOID *OpenProtocolInformation;
    VOID *ProtocolsPerHandle;
    EFI_STATUS (EFIAPI *LocateHandleBuffer)(IN EFI_LOCATE_SEARCH_TYPE SearchType, IN EFI_GUID *Protocol OPTIONAL, IN VOID *SearchKey OPTIONAL, OUT UINTN *NoHandles, OUT EFI_HANDLE **Buffer);
    EFI_STATUS (EFIAPI *LocateProtocol)(IN EFI_GUID *Protocol, IN VOID *Registration OPTIONAL, OUT VOID **Interface);
} EFI_BOOT_SERVICES;

typedef struct {
    EFI_TABLE_HEADER                Hdr;
    CHAR16                          *FirmwareVendor;
    UINT32                          FirmwareRevision;
    UINT32                          Pad0;
    EFI_HANDLE                      ConsoleInHandle;
    EFI_SIMPLE_TEXT_INPUT_PROTOCOL  *ConIn;
    EFI_HANDLE                      ConsoleOutHandle;
    EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *ConOut;
    EFI_HANDLE                      StandardErrorHandle;
    EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *StdErr;
    VOID                            *RuntimeServices;
    EFI_BOOT_SERVICES               *BootServices;
    UINTN                           NumberOfTableEntries;
    VOID                            *ConfigurationTable;
} EFI_SYSTEM_TABLE;

typedef struct {
    UINT32            Revision;
    UINT32            Pad0;
    EFI_HANDLE        ParentHandle;
    EFI_SYSTEM_TABLE  *SystemTable;
    EFI_HANDLE        DeviceHandle;
    VOID              *FilePath;
    VOID              *Reserved;
    UINT32            LoadOptionsSize;
    UINT32            Pad1;
    VOID              *LoadOptions;
    VOID              *ImageBase;
    UINT64            ImageSize;
    EFI_MEMORY_TYPE   ImageCodeType;
    EFI_MEMORY_TYPE   ImageDataType;
    VOID              *Unload;
} EFI_LOADED_IMAGE_PROTOCOL;

#define EFI_FILE_MODE_READ   0x0000000000000001ULL

typedef struct EFI_FILE_PROTOCOL EFI_FILE_PROTOCOL;
struct EFI_FILE_PROTOCOL {
    UINT64 Revision;
    EFI_STATUS (EFIAPI *Open)(IN EFI_FILE_PROTOCOL *This, OUT EFI_FILE_PROTOCOL **NewHandle, IN CHAR16 *FileName, IN UINT64 OpenMode, IN UINT64 Attributes);
    EFI_STATUS (EFIAPI *Close)(IN EFI_FILE_PROTOCOL *This);
    EFI_STATUS (EFIAPI *Delete)(IN EFI_FILE_PROTOCOL *This);
    EFI_STATUS (EFIAPI *Read)(IN EFI_FILE_PROTOCOL *This, IN OUT UINTN *BufferSize, OUT VOID *Buffer);
    EFI_STATUS (EFIAPI *Write)(IN EFI_FILE_PROTOCOL *This, IN OUT UINTN *BufferSize, IN VOID *Buffer);
    EFI_STATUS (EFIAPI *GetPosition)(IN EFI_FILE_PROTOCOL *This, OUT UINT64 *Position);
    EFI_STATUS (EFIAPI *SetPosition)(IN EFI_FILE_PROTOCOL *This, IN UINT64 Position);
    EFI_STATUS (EFIAPI *GetInfo)(IN EFI_FILE_PROTOCOL *This, IN EFI_GUID *InformationType, IN OUT UINTN *BufferSize, OUT VOID *Buffer);
    VOID *SetInfo;
    VOID *Flush;
};

typedef struct EFI_SIMPLE_FILE_SYSTEM_PROTOCOL EFI_SIMPLE_FILE_SYSTEM_PROTOCOL;
struct EFI_SIMPLE_FILE_SYSTEM_PROTOCOL {
    UINT64 Revision;
    EFI_STATUS (EFIAPI *OpenVolume)(IN EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *This, OUT EFI_FILE_PROTOCOL **Root);
};

typedef struct {
    UINT64 Size;
    UINT64 FileSize;
    UINT64 PhysicalSize;
    UINT8  CreateTime[16];
    UINT8  LastAccessTime[16];
    UINT8  ModificationTime[16];
    UINT64 Attribute;
    CHAR16 FileName[256];
} EFI_FILE_INFO;

/* Verify critical UEFI 2.10 AArch64 struct offsets at compile time */
_Static_assert(offsetof(EFI_SYSTEM_TABLE, ConIn) == 48, "ST.ConIn offset");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, ConOut) == 64, "ST.ConOut offset");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, BootServices) == 96, "ST.BootServices offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, AllocatePages) == 0x28, "BS.AllocatePages offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, FreePages) == 0x30, "BS.FreePages offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, GetMemoryMap) == 0x38, "BS.GetMemoryMap offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, AllocatePool) == 0x40, "BS.AllocatePool offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, FreePool) == 0x48, "BS.FreePool offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, HandleProtocol) == 0x98, "BS.HandleProtocol offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, ExitBootServices) == 0xE8, "BS.ExitBootServices offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, Stall) == 0xF8, "BS.Stall offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, SetWatchdogTimer) == 0x100, "BS.SetWatchdogTimer offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, LocateHandleBuffer) == 0x138, "BS.LocateHandleBuffer offset");
_Static_assert(offsetof(EFI_LOADED_IMAGE_PROTOCOL, DeviceHandle) == 0x18, "LI.DeviceHandle offset");
_Static_assert(offsetof(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL, OpenVolume) == 0x08, "SFS.OpenVolume offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Open) == 0x08, "File.Open offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Close) == 0x10, "File.Close offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Read) == 0x20, "File.Read offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, GetInfo) == 0x40, "File.GetInfo offset");

/* Hand-off descriptor passed to the position-independent trampoline page */
typedef struct {
    UINT64 FdSrc;        /* +0x00 */
    UINT64 FdDst;        /* +0x08 */
    UINT64 FdSize;       /* +0x10 */
    UINT64 PayloadSrc;   /* +0x18 */
    UINT64 PayloadDst;   /* +0x20 */
    UINT64 PayloadSize;  /* +0x28 */
    UINT64 MailboxAddr;  /* +0x30 */
    UINT64 MailboxMagic; /* +0x38 */
    UINT64 CookieAddr;   /* +0x40 */
    UINT64 MailboxAddr2; /* +0x48 */
    UINT64 FdtSrc;       /* +0x50 */
    UINT64 FdtDst;       /* +0x58 */
    UINT64 FdtSize;      /* +0x60 */
} HANDOFF_ARGS;

_Static_assert(offsetof(HANDOFF_ARGS, FdtSrc) == 80, "HANDOFF_ARGS.FdtSrc offset");
_Static_assert(offsetof(HANDOFF_ARGS, FdtDst) == 88, "HANDOFF_ARGS.FdtDst offset");
_Static_assert(offsetof(HANDOFF_ARGS, FdtSize) == 96, "HANDOFF_ARGS.FdtSize offset");

#endif /* ICELAND_EFI_MINIMAL_H */
