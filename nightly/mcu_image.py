"""Qualified RP2350 A/B conversion, copied from fo-lab programmers.

Source: flipperdevices/fo-lab c897a39687c82a7a7cf00e42f5dfcfa6b2131f5d,
fo_lab/programmers/{mcu.py,mcu_ab.py}. These pure functions are unchanged.
The host programmer independently validates bounds and verifies the write.
Unknown partition layouts require operator qualification before use.
"""
import hashlib
import struct

def uf2_hex(data, flash_end):
    if not data or len(data) % 512 or len(data) > 32 * 1024**2:
        raise ValueError('UF2 must contain complete 512-byte blocks')
    chunks, seen = {}, set()
    declared = None
    for offset in range(0, len(data), 512):
        block = data[offset:offset + 512]
        magic0, magic1, flags, address, size, number, count, family = struct.unpack('<8I', block[:32])
        if (magic0, magic1, struct.unpack('<I', block[508:])[0]) != (0x0A324655, 0x9E5D5157, 0x0AB16F30):
            raise ValueError('invalid UF2 magic')
        if declared is None:
            declared = count
        if count != declared or count != len(data) // 512 or number >= count or number in seen:
            raise ValueError('incomplete or duplicate UF2 sequence')
        seen.add(number)
        if flags != 0x2000 or family not in (0xe48bff57, 0xe48bff58, 0xe48bff59, 0xe48bff5b):
            raise ValueError('UF2 must be an absolute/data or ARM RP2350 flash image without extensions')
        if not 0 < size <= 476 or size % 4 or address % 4:
            raise ValueError('invalid UF2 payload size/alignment')
        # OpenOCD erases sectors. No sector touching the reserved region may
        # be selected, including a partial final sector of the image.
        if not 0x10000000 <= address < address + size <= flash_end or flash_end % 4096:
            raise ValueError('UF2 writes outside the configured firmware region')
        if address in chunks:
            raise ValueError('overlapping UF2 payloads')
        chunks[address] = block[32:32 + size]
    def record(address, kind, payload):
        row = bytes([len(payload), address >> 8, address & 255, kind]) + payload
        return ':' + (row + bytes([-sum(row) & 255])).hex().upper()
    lines, high, previous_end = [], None, 0
    for address, payload in sorted(chunks.items()):
        if address < previous_end:
            raise ValueError('overlapping UF2 payloads')
        previous_end = address + len(payload)
        index = 0
        while index < len(payload):
            here = address + index
            if high != here >> 16:
                high = here >> 16
                lines.append(record(0, 4, high.to_bytes(2, 'big')))
            size = min(16, len(payload) - index, 65536 - (here & 65535))
            lines.append(record(here & 65535, 0, payload[index:index + size]))
            index += size
    return '\n'.join(lines + [':00000001FF']) + '\n'


BASE = 0x10000000


SLOT_A = BASE + 0x2000


SLOT_SIZE = 0x780000


SLOT_B = SLOT_A + SLOT_SIZE


DATA_START = SLOT_B + SLOT_SIZE


TABLE_SHA256 = 'fd72b5df37caaaf0f335b21279a9630d297bbec5d6731ac0c4732b291827a520'


def uf2_block(address, payload, number, count, family=0xe48bff57, flags=0x2000):
    assert len(payload) == 256
    return (struct.pack('<8I', 0x0A324655, 0x9E5D5157, flags, address, 256,
                        number, count, family) + payload + bytes(220)
            + struct.pack('<I', 0x0AB16F30))


def swd_image(firmware, table):
    if hashlib.sha256(table).hexdigest() != TABLE_SHA256:
        raise ValueError('unqualified partition table; check layout and NVM boundary')
    # picotool 2.3.1 gen_abs_block(): RP2350-E10 USB bootrom workaround,
    # explicitly tagged IGNORE_BLOCK. It must never become an SWD NVM write.
    # https://github.com/raspberrypi/picotool/blob/2.3.1/elf2uf2/elf2uf2.cpp
    ignored = bytearray(uf2_block(0x10ffff00, bytes([0xef]) * 256, 0, 2, flags=0xa000))
    struct.pack_into('<I', ignored, 288, 0x9957e304)
    if firmware[:512] == ignored:
        firmware = firmware[512:]
    uf2_hex(firmware, BASE + SLOT_SIZE)  # magic, bounds, count, overlaps
    pages = {}
    for offset in range(0, len(firmware), 512):
        block = firmware[offset:offset + 512]
        _, _, _, address, size, _, _, family = struct.unpack('<8I', block[:32])
        if family != 0xe48bff59 or size != 256 or address % 256:
            raise ValueError('expected RP2350 ARM secure firmware with 256-byte pages')
        pages[address] = block[32:288]
    if sorted(pages) != list(range(BASE, BASE + len(pages) * 256, 256)):
        raise ValueError('firmware must start at XIP base and contain contiguous pages')
    # Match the upstream SWD recipe: table at 0, firmware at slot A, erase
    # slot B header. Fill complete sectors so no stale backup table survives.
    output = {address: bytes([0xff]) * 256 for address in range(BASE, SLOT_A, 256)}
    output[BASE] = table[32:288]
    output.update({address + 0x2000: payload for address, payload in pages.items()})
    end = SLOT_A + len(pages) * 256
    output.update({address: bytes([0xff]) * 256
                   for address in range(end, (end + 4095) & ~4095, 256)})
    output.update({address: bytes([0xff]) * 256 for address in range(SLOT_B, SLOT_B + 4096, 256)})
    result = b''.join(uf2_block(address, payload, number, len(output))
                      for number, (address, payload) in enumerate(sorted(output.items())))
    uf2_hex(result, DATA_START)
    return result


