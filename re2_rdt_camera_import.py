bl_info = {
    "name": "Resident Evil 2 RDT Cameras",
    "author": "SonicBlue",
    "version": (2, 4, 0),
    "blender": (3, 0, 0),
    "location": "File > Import > Resident Evil 2 RDT Cameras",
    "description": "Import Resident Evil 2 room cameras, RoomCut backgrounds, MD1 object models and "
                   "SCA collision in metres from a room picker (PC game folder) or RDT files",
    "category": "Import-Export",
}

import math
import struct
import tempfile
import zlib
from pathlib import Path

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, StringProperty
from bpy.types import OperatorFileListElement
from bpy_extras.io_utils import ImportHelper
from mathutils import Vector

RDT_HEADER_SIZE = 0x64
RDT_CUT_OFS = 0x24
RDT_CUT_SIZE = 32
CAMERAS_COLLECTION = "Cameras"
COLLISIONS_COLLECTION = "Collisions"
BACKGROUNDS_COLLECTION = "Backgrounds"

# The collision/height data uses 1800 units per metre; 1 Blender unit = 1 m.
GAME_SCALE = 1.0 / 1800.0


def read_cuts(path):
    data = Path(path).read_bytes()
    if len(data) < RDT_HEADER_SIZE:
        raise ValueError("file is smaller than an RDT header")

    count = data[1]
    offset = struct.unpack_from("<I", data, RDT_CUT_OFS)[0]
    if offset in (0, 0xFFFFFFFF) or offset + count * RDT_CUT_SIZE > len(data):
        raise ValueError(f"invalid camera table (nCut={count}, pRcut=0x{offset:X})")

    cuts = []
    for i in range(count):
        end_flg, view_r, px, py, pz, rx, ry, rz, sp = struct.unpack_from(
            "<HH6iI", data, offset + i * RDT_CUT_SIZE
        )
        cuts.append(
            {
                "index": i,
                "end_flg": end_flg,
                "view_r": view_r,
                "pos": (px, py, pz),
                "focus": (rx, ry, rz),
                "sprite": sp,
            }
        )
    return cuts


ROOMCUT_ENTRIES = 7 * 32 * 16
MODELS_COLLECTION = "Room Objects"

SCD_OPCODE_SIZE = {
    0x00: 1, 0x01: 2, 0x02: 1, 0x03: 4, 0x04: 4, 0x05: 2, 0x06: 4, 0x07: 4,
    0x08: 2, 0x09: 4, 0x0A: 3, 0x0B: 1, 0x0C: 1, 0x0D: 6, 0x0E: 2, 0x0F: 4,
    0x10: 2, 0x11: 4, 0x12: 2, 0x13: 4, 0x14: 6, 0x15: 2, 0x16: 2, 0x17: 6,
    0x18: 2, 0x19: 2, 0x1A: 2, 0x1B: 6, 0x1C: 1, 0x1D: 4, 0x1E: 1, 0x1F: 1,
    0x20: 1, 0x21: 4, 0x22: 4, 0x23: 6, 0x24: 4, 0x25: 3, 0x26: 6, 0x27: 4,
    0x28: 1, 0x29: 2, 0x2A: 1, 0x2B: 6, 0x2C: 20, 0x2D: 38, 0x2E: 3, 0x2F: 4,
    0x30: 1, 0x31: 1, 0x32: 8, 0x33: 8, 0x34: 4, 0x35: 3, 0x36: 12, 0x37: 4,
    0x38: 3, 0x39: 8, 0x3A: 16, 0x3B: 32, 0x3C: 2, 0x3D: 3, 0x3E: 6, 0x3F: 4,
    0x40: 8, 0x41: 10, 0x42: 1, 0x43: 4, 0x44: 22, 0x45: 5, 0x46: 10, 0x47: 2,
    0x48: 16, 0x49: 8, 0x4A: 2, 0x4B: 3, 0x4C: 5, 0x4D: 22, 0x4E: 22, 0x4F: 4,
    0x50: 4, 0x51: 6, 0x52: 6, 0x53: 6, 0x54: 22, 0x55: 6, 0x56: 4, 0x57: 8,
    0x58: 4, 0x59: 4, 0x5A: 2, 0x5B: 2, 0x5C: 3, 0x5D: 2, 0x5E: 2, 0x5F: 2,
    0x60: 14, 0x61: 4, 0x62: 2, 0x63: 1, 0x64: 16, 0x65: 2, 0x66: 1, 0x67: 28,
    0x68: 40, 0x69: 30, 0x6A: 6, 0x6B: 4, 0x6C: 1, 0x6D: 4, 0x6E: 6, 0x6F: 2,
    0x70: 1, 0x71: 1, 0x72: 16, 0x73: 8, 0x74: 4, 0x75: 22, 0x76: 3, 0x77: 4,
    0x78: 6, 0x79: 1, 0x7A: 16, 0x7B: 16, 0x7C: 6, 0x7D: 6, 0x7E: 6, 0x7F: 6,
    0x80: 2, 0x81: 3, 0x82: 3, 0x83: 1, 0x84: 2, 0x85: 6, 0x86: 1, 0x87: 1,
    0x88: 3, 0x89: 1, 0x8A: 6, 0x8B: 6, 0x8C: 8, 0x8D: 24, 0x8E: 24,
}


class _ADT:
    """ADT decompressor used by RoomCut backgrounds (reevengi-tools algorithm)."""

    def __init__(self):
        self.src = b""
        self.srcOffset = 0
        self.srcByte = 0
        self.srcNumBit = 0

    def read_bits(self, numBits):
        orMask = 0
        finalValue = self.srcByte
        while numBits > self.srcNumBit:
            numBits -= self.srcNumBit
            andMask = (1 << self.srcNumBit) - 1
            andMask &= finalValue
            andMask <<= numBits
            if self.srcOffset >= len(self.src):
                self.srcByte = 0
            else:
                self.srcByte = self.src[self.srcOffset]
                self.srcOffset += 1
            finalValue = self.srcByte
            self.srcNumBit = 8
            orMask |= andMask
        self.srcNumBit -= numBits
        finalValue >>= self.srcNumBit
        return (finalValue & ((1 << numBits) - 1)) | orMask

    def read_bit(self):
        self.srcNumBit -= 1
        if self.srcNumBit < 0:
            self.srcNumBit = 7
            if self.srcOffset >= len(self.src):
                self.srcByte = 0
            else:
                self.srcByte = self.src[self.srcOffset]
                self.srcOffset += 1
        return (self.srcByte >> self.srcNumBit) & 1

    def read_bitfield(self):
        numZeroBits = 0
        value = 1
        while self.read_bit() == 0:
            numZeroBits += 1
        while numZeroBits > 0:
            value = self.read_bit() + (value << 1)
            numZeroBits -= 1
        return value

    def read_bitfield_array(self, array, curIndex):
        while True:
            curIndex = array["tree"][curIndex][self.read_bit()]
            if curIndex < array["length"]:
                return curIndex

    def init_array(self, length):
        return {
            "length": length,
            "ptr8": [[-1, -1] for _ in range(length)],
            "ptr4": [-1] * length,
            "tree": [[-1, -1] for _ in range(length * 2)],
        }

    def init_unpack_block_array(self, array):
        tmp = [0] * 18
        for i in range(16):
            tmp[i + 2] = ((tmp[i + 1] + self.freqArray[i + 1]) << 1) & 0xFFFF
        for i in range(18):
            for j in range(array["length"]):
                if array["ptr8"][j][1] == i:
                    array["ptr8"][j][0] = tmp[i] & 0xFFFF
                    tmp[i] = (tmp[i] + 1) & 0xFFFF

    def init_unpack_block_array2(self, array):
        length = array["length"]
        tree = array["tree"]
        index = length + 1
        tree[length][0] = tree[length][1] = -1
        tree[index][0] = tree[index][1] = -1
        for i in range(length):
            node = length
            nbits = array["ptr8"][i][1]
            start = array["ptr8"][i][0]
            for j in range(nbits):
                curMask = 1 << (nbits - j - 1)
                side = 1 if (curMask & start) else 0
                if j + 1 == nbits:
                    tree[node][side] = i
                    break
                if tree[node][side] == -1:
                    tree[node][side] = index
                    tree[index][0] = tree[index][1] = -1
                    node = index
                    index += 1
                else:
                    node = tree[node][side]
        return length

    def init_unpack_block(self):
        a1, a2, a3 = self.array1, self.array2, self.array3
        self.freqArray = [0] * 17

        prevValue = 0
        for i in range(a1["length"]):
            if self.read_bit():
                a1["ptr8"][i][1] = self.read_bitfield() ^ prevValue
            else:
                a1["ptr8"][i][1] = prevValue
            prevValue = a1["ptr8"][i][1]

        for i in range(a1["length"]):
            n = a1["ptr8"][i][1]
            if n <= 16:
                self.freqArray[n] += 1
        self.init_unpack_block_array(a1)
        tmpBufLen = self.init_unpack_block_array2(a1)

        tmp = [0] * a2["length"]
        curBit = self.read_bit()
        x = 0
        while x < a2["length"]:
            if curBit:
                curBitfield = self.read_bitfield()
                for i in range(curBitfield):
                    tmp[x + i] = self.read_bitfield_array(a1, tmpBufLen)
                x += curBitfield
                curBit = 0
                continue
            curBitfield = self.read_bitfield()
            if curBitfield > 0:
                for i in range(curBitfield):
                    tmp[x + i] = 0
                x += curBitfield
            curBit = 1

        j = 0
        for i in range(a2["length"]):
            j ^= tmp[i]
            a2["ptr8"][i][1] = j

        self.freqArray = [0] * 17
        for i in range(a2["length"]):
            n = a2["ptr8"][i][1]
            if n <= 16:
                self.freqArray[n] += 1
        self.init_unpack_block_array(a2)

        prevValue = 0
        for i in range(a3["length"]):
            if self.read_bit():
                a3["ptr8"][i][1] = self.read_bitfield() ^ prevValue
            else:
                a3["ptr8"][i][1] = prevValue
            prevValue = a3["ptr8"][i][1]

        self.freqArray = [0] * 17
        for i in range(a3["length"]):
            n = a3["ptr8"][i][1]
            if n <= 16:
                self.freqArray[n] += 1
        self.init_unpack_block_array(a3)

    def decompress(self, src):
        self.src = src
        self.srcOffset = 4
        self.srcByte = 0
        self.srcNumBit = 0
        self.array1 = self.init_array(0x10)
        self.array2 = self.init_array(0x200)
        self.array3 = self.init_array(0x10)

        dst = bytearray(0x8000)
        dstOffset = 0
        tmp16k = bytearray(0x4000)
        tmp16kOffset = 0

        blockLength = self.read_bits(8) | (self.read_bits(8) << 8)
        while blockLength > 0 and self.srcOffset < len(src) and src[self.srcOffset] != 0:
            self.init_unpack_block()
            tmpBufLen = self.init_unpack_block_array2(self.array2)
            tmpBufLen1 = self.init_unpack_block_array2(self.array3)

            curBlockLength = 0
            while curBlockLength < blockLength:
                curBitfield = self.read_bitfield_array(self.array2, tmpBufLen)
                if curBitfield < 0x100:
                    if dstOffset + 1 > len(dst):
                        dst.extend(b"\x00" * 0x8000)
                    dst[dstOffset] = curBitfield
                    dstOffset += 1
                    tmp16k[tmp16kOffset] = curBitfield
                    tmp16kOffset = (tmp16kOffset + 1) & 0x3FFF
                else:
                    numValues = curBitfield - 0xFD
                    curBitfield = self.read_bitfield_array(self.array3, tmpBufLen1)
                    if curBitfield != 0:
                        numBits = curBitfield - 1
                        curBitfield = self.read_bits(numBits) & 0xFFFF
                        curBitfield += 1 << numBits
                    if dstOffset + numValues > len(dst):
                        dst.extend(b"\x00" * 0x8000)
                    startOffset = (tmp16kOffset - curBitfield - 1) & 0x3FFF
                    for _ in range(numValues):
                        dst[dstOffset] = tmp16k[startOffset]
                        dstOffset += 1
                        tmp16k[tmp16kOffset] = tmp16k[startOffset]
                        tmp16kOffset = (tmp16kOffset + 1) & 0x3FFF
                        startOffset = (startOffset + 1) & 0x3FFF
                curBlockLength += 1

            blockLength = self.read_bits(8) | (self.read_bits(8) << 8)

        return bytes(dst[:dstOffset])


def _rdt_stage_room(path):
    stem = Path(path).stem
    if len(stem) < 8 or not stem.upper().startswith("ROOM"):
        return None
    stage_char = stem[4].upper()
    try:
        if "1" <= stage_char <= "7":
            stage = int(stage_char, 16)
        elif "A" <= stage_char <= "G":
            # The A-G room sets are the alternate versions of stages 1-7.
            stage = ord(stage_char) - ord("A") + 1
        else:
            return None
        room = int(stem[5:7], 16)
    except ValueError:
        return None
    if not 1 <= stage <= 7:
        return None
    return stage, room


def find_roomcut(rdt_path):
    for parent in Path(rdt_path).resolve().parents:
        candidate = parent / "Common" / "bin" / "roomcut.bin"
        if candidate.is_file():
            return candidate
    return None


def _roomcut_payload(roomcut_path, stage, room, camera):
    index = ((stage - 1) * 32 + room) * 16 + camera
    if not 0 <= index < ROOMCUT_ENTRIES:
        return None
    size = roomcut_path.stat().st_size
    with roomcut_path.open("rb") as fp:
        fp.seek(index * 4)
        offset = struct.unpack("<I", fp.read(4))[0]
        if index + 1 < ROOMCUT_ENTRIES:
            fp.seek((index + 1) * 4)
            next_offset = struct.unpack("<I", fp.read(4))[0]
        else:
            next_offset = size
        if offset >= size or next_offset <= offset:
            return None
        fp.seek(offset)
        return fp.read(next_offset - offset)


def _adt_build_rgb(raw):
    if len(raw) < 0x28000:
        return None
    img = bytearray(320 * 240 * 2)
    for y in range(240):
        row = y * 640
        src = y * 0x200
        img[row:row + 0x200] = raw[src:src + 0x200]
        if y < 128:
            src2 = 0x20000 + y * 0x100
        else:
            src2 = 0x20080 + (y - 128) * 0x100
        img[row + 0x200:row + 0x280] = raw[src2:src2 + 0x80]
    rgb = bytearray(320 * 240 * 3)
    for i in range(320 * 240):
        v = img[i * 2] | (img[i * 2 + 1] << 8)
        rgb[i * 3] = (v & 0x1F) * 255 // 31
        rgb[i * 3 + 1] = ((v >> 5) & 0x1F) * 255 // 31
        rgb[i * 3 + 2] = ((v >> 10) & 0x1F) * 255 // 31
    return bytes(rgb)


def _write_png(path, width, height, rgb):
    raw = b"".join(
        b"\x00" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height)
    )

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(
            ">I", zlib.crc32(tag + data) & 0xFFFFFFFF
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    path.write_bytes(png)


def make_background(rdt_path, roomcut_path, cut, cache_dir):
    stage_room = _rdt_stage_room(rdt_path)
    if stage_room is None or roomcut_path is None:
        return None
    stage, room = stage_room
    cache_dir.mkdir(parents=True, exist_ok=True)
    png_path = cache_dir / f"{Path(rdt_path).stem}_CUT{cut:02d}.png"
    if png_path.is_file():
        return png_path
    payload = _roomcut_payload(roomcut_path, stage, room, cut)
    if not payload:
        return None
    rgb = _adt_build_rgb(_ADT().decompress(payload))
    if rgb is None:
        return None
    _write_png(png_path, 320, 240, rgb)
    return png_path


def _sca_records(rdt_data):
    if len(rdt_data) < 0x24:
        return None, []
    offset = struct.unpack_from("<I", rdt_data, 0x20)[0]
    if offset in (0, 0xFFFFFFFF) or offset + 16 > len(rdt_data):
        return None, []
    _, _, count, ceiling, _ = struct.unpack_from("<hhIii", rdt_data, offset)
    records = []
    for i in range(max(0, count - 1)):
        pos = offset + 16 + i * 16
        if pos + 16 > len(rdt_data):
            break
        records.append(struct.unpack_from("<hhHHHHI", rdt_data, pos))
    return ceiling, records


def _collision_material():
    mat = bpy.data.materials.get("RE2 Collision")
    if mat is None:
        mat = bpy.data.materials.new("RE2 Collision")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (0.0, 1.0, 0.4, 1.0)
    em.inputs["Strength"].default_value = 2.0
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    mat.diffuse_color = (0.0, 1.0, 0.4, 1.0)
    return mat


def _collision_mode(coll):
    mode = coll.get("re2_collision_mode")
    if mode in ("WIRE", "WIREFRAME"):
        return mode
    for obj in coll.objects:
        if obj.get("re2_rdt_collision") and (obj.modifiers or obj.data.materials):
            return "WIREFRAME"
    return "WIRE"


def _apply_collision_mode(coll, mode):
    mat = _collision_material() if mode == "WIREFRAME" else None
    for obj in coll.objects:
        if not obj.get("re2_rdt_collision"):
            continue
        if mode == "WIREFRAME":
            obj.display_type = "TEXTURED"
            if not any(mod.type == "WIREFRAME" for mod in obj.modifiers):
                mod = obj.modifiers.new("Wire", "WIREFRAME")
                mod.thickness = 0.02
                mod.use_replace = True
            obj.data.materials.clear()
            if mat is not None:
                obj.data.materials.append(mat)
        else:
            for mod in list(obj.modifiers):
                if mod.type == "WIREFRAME":
                    obj.modifiers.remove(mod)
            obj.data.materials.clear()
            obj.display_type = "WIRE"
        obj.color = (0.0, 1.0, 0.4, 1.0)
    coll["re2_collision_mode"] = mode
    coll.hide_render = mode == "WIRE"


def _scd_placements(data):
    placements = []
    header_offsets = [
        0x08, 0x0C, 0x10, 0x14, 0x18, 0x1C, 0x20, 0x24, 0x28, 0x2C,
        0x30, 0x34, 0x38, 0x3C, 0x40, 0x44, 0x48, 0x4C, 0x50, 0x54,
        0x58, 0x5C, 0x60,
    ]
    sections = []
    for off in header_offsets:
        if off + 4 <= len(data):
            value = struct.unpack_from("<I", data, off)[0]
            if 0 < value < len(data):
                sections.append(value)

    for field in (0x48, 0x4C):
        if field + 4 > len(data):
            continue
        block = struct.unpack_from("<I", data, field)[0]
        if not block or block == 0xFFFFFFFF or block + 2 > len(data):
            continue
        block_end = min([v for v in sections if v > block] + [len(data)])
        n_data = struct.unpack_from("<H", data, block)[0]
        if n_data < 2 or block + n_data > block_end:
            continue

        event_starts = []
        for i in range((n_data - 2) // 2):
            off = struct.unpack_from("<H", data, block + 2 + i * 2)[0]
            if off not in (0, 0xFFFF):
                start = block + off
                if block < start < block_end:
                    event_starts.append(start)

        starts = sorted(set([block + n_data] + event_starts))
        starts = [s for s in starts if block <= s < block_end]
        for i, start in enumerate(starts):
            end = starts[i + 1] if i + 1 < len(starts) else block_end
            end = min(end, block_end)
            pos = start
            while pos < end:
                opcode = data[pos]
                size = SCD_OPCODE_SIZE.get(opcode)
                if opcode == 0x0F and pos + 1 < end:
                    size = 4 + data[pos + 1]
                elif opcode == 0x12 and pos + 1 < end:
                    size = 2 + data[pos + 1]
                if not size or size <= 0 or pos + size > end:
                    break
                if opcode == 0x2D and size >= 38 and pos + 38 <= end:
                    om_no = data[pos + 1]
                    pos_x, pos_y, pos_z = struct.unpack_from("<hhh", data, pos + 14)
                    cdir_x, cdir_y, cdir_z = struct.unpack_from("<hhh", data, pos + 20)
                    placements.append(
                        {
                            "om_no": om_no,
                            "pos": (pos_x, pos_y, pos_z),
                            "cdir": (cdir_x, cdir_y, cdir_z),
                        }
                    )
                pos += size

    seen = set()
    unique = []
    for placement in placements:
        key = (placement["om_no"], placement["pos"], placement["cdir"])
        if key not in seen:
            seen.add(key)
            unique.append(placement)
    return unique


def _tim_info(data, offset):
    if offset + 8 > len(data) or data[offset] != 0x10:
        return None
    flags = struct.unpack_from("<I", data, offset + 4)[0]
    pixel_mode = flags & 7
    clut_flag = (flags >> 3) & 1
    pos = offset + 8
    clut = None
    if clut_flag:
        if pos + 12 > len(data):
            return None
        clut_size, clut_x, clut_y, clut_w, clut_h = struct.unpack_from(
            "<IHHHH", data, pos
        )
        if clut_size < 12 or pos + clut_size > len(data):
            return None
        clut = {
            "x": clut_x,
            "y": clut_y,
            "width": clut_w,
            "height": clut_h,
            "data": data[pos + 12:pos + clut_size],
        }
        pos += clut_size
    if pos + 12 > len(data):
        return None
    image_size, image_x, image_y, image_w, image_h = struct.unpack_from(
        "<IHHHH", data, pos
    )
    if image_size < 12 or pos + image_size > len(data):
        return None
    pixels = data[pos + 12:pos + image_size]
    if pixel_mode == 0:
        width = image_w * 4
    elif pixel_mode == 1:
        width = image_w * 2
    elif pixel_mode == 2:
        width = image_w
    else:
        width = (image_w * 2) // 3
    return {
        "pixel_mode": pixel_mode,
        "clut": clut,
        "width": width,
        "height": image_h,
        "pixels": pixels,
    }


def _tim_palette_color(tim, palette_index, color_index):
    pixel_mode = tim["pixel_mode"]
    clut = tim["clut"]
    if pixel_mode in (0, 1):
        if clut is None:
            return 0
        colors = 256 if pixel_mode == 1 else 16
        count = max(1, (clut["width"] // colors) * clut["height"])
        palette_index = min(max(0, palette_index), count - 1)
        base = (palette_index * colors + color_index) * 2
        pal = clut["data"]
        if base + 1 >= len(pal):
            return 0
        return pal[base] | (pal[base + 1] << 8)
    if pixel_mode == 2:
        base = color_index * 2
        px = tim["pixels"]
        if base + 1 >= len(px):
            return 0
        return px[base] | (px[base + 1] << 8)
    return 0


def _tim_rgb(tim, palette_index):
    width = tim["width"]
    height = tim["height"]
    pixel_mode = tim["pixel_mode"]
    pixels = tim["pixels"]
    rgb = bytearray(width * height * 3)
    for y in range(height):
        for x in range(width):
            if pixel_mode == 1:
                pos = y * width + x
                if pos >= len(pixels):
                    continue
                color_index = pixels[pos]
            elif pixel_mode == 0:
                pos = (y * width + x) // 2
                if pos >= len(pixels):
                    continue
                byte = pixels[pos]
                color_index = (byte & 0x0F) if (x & 1) == 0 else (byte >> 4)
            elif pixel_mode == 2:
                pos = (y * width + x) * 2
                if pos + 1 >= len(pixels):
                    continue
                value = pixels[pos] | (pixels[pos + 1] << 8)
                out = (y * width + x) * 3
                rgb[out] = (value & 0x1F) * 255 // 31
                rgb[out + 1] = ((value >> 5) & 0x1F) * 255 // 31
                rgb[out + 2] = ((value >> 10) & 0x1F) * 255 // 31
                continue
            else:
                continue
            value = _tim_palette_color(tim, palette_index, color_index)
            out = (y * width + x) * 3
            rgb[out] = (value & 0x1F) * 255 // 31
            rgb[out + 1] = ((value >> 5) & 0x1F) * 255 // 31
            rgb[out + 2] = ((value >> 10) & 0x1F) * 255 // 31
    return bytes(rgb)


def _md1_objects(data, offset):
    if offset + 12 > len(data):
        return []
    _p_texture, _pad, object_count = struct.unpack_from("<III", data, offset)
    if object_count == 0 or object_count % 2:
        return []
    count = object_count // 2
    base = offset + 12
    if base + count * 28 > len(data):
        return []
    objects = []
    for i in range(count):
        idx = struct.unpack_from("<14I", data, base + i * 28)
        vert_count = idx[1]
        vert_offset = idx[0]
        if base + vert_offset + vert_count * 8 > len(data):
            continue
        verts = [
            struct.unpack_from("<4h", data, base + vert_offset + v * 8)[:3]
            for v in range(vert_count)
        ]
        faces = []

        tri_count = idx[5]
        tri_prim = idx[4]
        tri_tex = idx[6]
        if base + tri_prim + tri_count * 12 <= len(data) and base + tri_tex + tri_count * 12 <= len(data):
            for t in range(tri_count):
                prim = struct.unpack_from("<6h", data, base + tri_prim + t * 12)
                tex = struct.unpack_from("<BBHBBHBBH", data, base + tri_tex + t * 12)
                indices = [prim[1], prim[3], prim[5]]
                if any(v < 0 or v >= vert_count for v in indices):
                    continue
                uvs = [(tex[0], tex[1]), (tex[3], tex[4]), (tex[6], tex[7])]
                faces.append((indices, uvs, tex[2], tex[5]))

        quad_count = idx[12]
        quad_prim = idx[11]
        quad_tex = idx[13]
        if base + quad_prim + quad_count * 16 <= len(data) and base + quad_tex + quad_count * 16 <= len(data):
            for q in range(quad_count):
                prim = struct.unpack_from("<8h", data, base + quad_prim + q * 16)
                tex = struct.unpack_from("<BBHBBHBBHBBH", data, base + quad_tex + q * 16)
                indices = [prim[1], prim[3], prim[5], prim[7]]
                if any(v < 0 or v >= vert_count for v in indices):
                    continue
                uvs = [
                    (tex[0], tex[1]),
                    (tex[3], tex[4]),
                    (tex[6], tex[7]),
                    (tex[9], tex[10]),
                ]
                faces.append((indices, uvs, tex[2], tex[5]))

        if faces:
            objects.append({"verts": verts, "faces": faces})
    return objects


def import_object_models(coll, origin, rdt_path, data, cache_dir, pack_textures):
    cache_dir.mkdir(parents=True, exist_ok=True)
    model_count = data[2]
    if model_count == 0 or 0x30 + 4 > len(data):
        return 0
    model_table = struct.unpack_from("<I", data, 0x30)[0]
    if (
        model_table == 0
        or model_table == 0xFFFFFFFF
        or model_table + model_count * 8 > len(data)
    ):
        return 0
    entries = [
        struct.unpack_from("<II", data, model_table + i * 8)
        for i in range(model_count)
    ]
    placements = _scd_placements(data)
    if not placements:
        return 0

    room_name = rdt_path.stem
    materials = {}
    imported = 0

    for placement_index, placement in enumerate(placements):
        om_no = placement["om_no"]
        if om_no >= len(entries):
            continue
        tim_offset, md1_offset = entries[om_no]
        if tim_offset in (0, 0xFFFFFFFF) or md1_offset in (0, 0xFFFFFFFF):
            continue
        tim = _tim_info(data, tim_offset)
        if tim is None:
            continue
        objects = _md1_objects(data, md1_offset)
        if not objects:
            continue

        pos_x, pos_y, pos_z = placement["pos"]
        cdir_x, cdir_y, cdir_z = placement["cdir"]
        angle = cdir_y * (2.0 * math.pi / 4096.0)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        for object_index, model in enumerate(objects):
            verts = []
            for x, y, z in model["verts"]:
                gx = x * cos_a - z * sin_a + pos_x
                gz = x * sin_a + z * cos_a + pos_z
                gy = y + pos_y
                verts.append((gx * GAME_SCALE, gz * GAME_SCALE, -gy * GAME_SCALE))

            face_indices = []
            face_uvs = []
            face_keys = []
            for indices, uvs, clut, tpage in model["faces"]:
                page = tpage & 0x1F
                color_mode = (tpage >> 7) & 3
                palette = (clut >> 6) & 0xF
                face_indices.append(tuple(indices))
                face_uvs.append(uvs)
                face_keys.append((page, color_mode, palette))

            if not face_indices:
                continue

            name = f"{room_name}_OM{om_no:02d}_{placement_index:02d}_{object_index:02d}"
            mesh = bpy.data.meshes.new(name)
            mesh.from_pydata(verts, [], face_indices)
            mesh.update()
            uv_layer = mesh.uv_layers.new(name="UVMap")

            face_materials = []
            for key in face_keys:
                page, color_mode, palette = key
                mat_key = (om_no, palette)
                mat = materials.get(mat_key)
                if mat is None:
                    image_name = f"{room_name}_OM{om_no:02d}_P{palette}"
                    png_path = cache_dir / f"{image_name}.png"
                    if not png_path.is_file():
                        _write_png(
                            png_path,
                            tim["width"],
                            tim["height"],
                            _tim_rgb(tim, palette),
                        )
                    image = bpy.data.images.load(str(png_path), check_existing=True)
                    image.name = image_name
                    if pack_textures and image.packed_file is None:
                        image.pack()
                    mat = bpy.data.materials.get(f"{image_name}_MAT")
                    if mat is None:
                        mat = bpy.data.materials.new(f"{image_name}_MAT")
                        mat.use_nodes = True
                        nodes = mat.node_tree
                        nodes.nodes.clear()
                        output = nodes.nodes.new("ShaderNodeOutputMaterial")
                        tex = nodes.nodes.new("ShaderNodeTexImage")
                        tex.image = image
                        tex.interpolation = "Closest"
                        emit = nodes.nodes.new("ShaderNodeEmission")
                        emit.inputs["Strength"].default_value = 1.0
                        nodes.links.new(tex.outputs["Color"], emit.inputs["Color"])
                        nodes.links.new(emit.outputs["Emission"], output.inputs["Surface"])
                    materials[mat_key] = mat
                face_materials.append(mat)

            for poly, uvs, key, mat in zip(
                mesh.polygons, face_uvs, face_keys, face_materials
            ):
                page = key[0]
                for loop_index, (tu, tv) in zip(poly.loop_indices, uvs):
                    u = (tu + page * 128 + 0.5) / tim["width"]
                    v = 1.0 - (tv + 0.5) / tim["height"]
                    uv_layer.data[loop_index].uv = (u, v)
                if mat.name not in [m.name for m in mesh.materials if m]:
                    mesh.materials.append(mat)
                poly.material_index = [m.name for m in mesh.materials].index(mat.name)
                poly.use_smooth = True

            obj = bpy.data.objects.new(name, mesh)
            coll.objects.link(obj)
            if origin is not None:
                obj.parent = origin
                obj.matrix_parent_inverse = origin.matrix_world.inverted()
            obj["re2_rdt_model"] = True
            obj["re2_rdt_file"] = str(rdt_path)
            imported += 1

    return imported


def _set_wireframe_object_color():
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            for space in area.spaces:
                if space.type == "VIEW_3D":
                    space.shading.wireframe_color_type = "OBJECT"
            area.tag_redraw()


def _add_collision_mesh(coll, origin, name, verts, faces, rdt_file):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    coll.objects.link(obj)
    if origin is not None:
        obj.parent = origin
        obj.matrix_parent_inverse = origin.matrix_world.inverted()
    obj.display_type = "WIRE"
    obj.color = (0.0, 1.0, 0.4, 1.0)
    obj["re2_rdt_collision"] = True
    obj["re2_rdt_file"] = rdt_file
    return obj


def _add_wire_box(coll, origin, name, x0, y0, z0, x1, y1, z1, rdt_file):
    verts = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (0, 1, 2, 3), (7, 6, 5, 4), (0, 4, 5, 1),
        (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0),
    ]
    return _add_collision_mesh(coll, origin, name, verts, faces, rdt_file)


def _prism(points, z0, z1):
    """Extrude a footprint polygon [(x, y), ...] (metres) from z0 to z1."""
    n = len(points)
    verts = [(px, py, z0) for px, py in points] + [(px, py, z1) for px, py in points]
    faces = [tuple(range(n)), tuple(range(2 * n - 1, n - 1, -1))]
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, j, n + j, n + i))
    return verts, faces


def _circle_points(cx, cz, r, segments=24):
    return [(cx + r * math.cos(2.0 * math.pi * i / segments),
             cz + r * math.sin(2.0 * math.pi * i / segments)) for i in range(segments)]


def _stadium_points_x(x0, z0, x1, z1, r, segments=10):
    """Oblong (stadium) footprint, long axis X, cap radius r."""
    cz = (z0 + z1) / 2.0
    left, right = x0 + r, x1 - r
    pts = []
    for i in range(segments + 1):          # right cap: -90..+90 deg
        a = -math.pi / 2.0 + math.pi * i / segments
        pts.append((right + r * math.cos(a), cz + r * math.sin(a)))
    for i in range(segments + 1):          # left cap: +90..+270 deg
        a = math.pi / 2.0 + math.pi * i / segments
        pts.append((left + r * math.cos(a), cz + r * math.sin(a)))
    return pts


def _stadium_points_z(x0, z0, x1, z1, r, segments=10):
    """Oblong (stadium) footprint, long axis Z, cap radius r."""
    cx = (x0 + x1) / 2.0
    near, far = z0 + r, z1 - r
    pts = []
    for i in range(segments + 1):          # far cap: 0..180 deg
        a = math.pi * i / segments
        pts.append((cx + r * math.cos(a), far + r * math.sin(a)))
    for i in range(segments + 1):          # near cap: 180..360 deg
        a = math.pi + math.pi * i / segments
        pts.append((cx + r * math.cos(a), near + r * math.sin(a)))
    return pts


def _slope_geometry(x0, z0, x1, z1, h, typ):
    """SCA_SLOPE: right-angled wedge; Type bits 4-5 pick rise axis and direction."""
    rises_negative = bool(typ & 0x10)
    along_z = bool(typ & 0x20)
    v = [(x0, z0, 0.0), (x1, z0, 0.0), (x1, z1, 0.0), (x0, z1, 0.0)]
    if along_z:
        if not rises_negative:             # rises along +Z (high at z1)
            v += [(x0, z1, h), (x1, z1, h)]
            faces = [(0, 1, 2, 3), (0, 1, 5, 4), (2, 3, 4, 5), (0, 4, 3), (1, 2, 5)]
        else:                              # rises along -Z (high at z0)
            v += [(x0, z0, h), (x1, z0, h)]
            faces = [(0, 1, 2, 3), (2, 3, 4, 5), (0, 1, 5, 4), (0, 4, 3), (1, 2, 5)]
    else:
        if not rises_negative:             # rises along +X (high at x1)
            v += [(x1, z0, h), (x1, z1, h)]
            faces = [(0, 1, 2, 3), (0, 4, 5, 3), (1, 2, 5, 4), (0, 1, 4), (2, 3, 5)]
        else:                              # rises along -X (high at x0)
            v += [(x0, z0, h), (x0, z1, h)]
            faces = [(0, 1, 2, 3), (1, 4, 5, 2), (0, 3, 5, 4), (0, 4, 1), (2, 5, 3)]
    return v, faces


def _curve_geometry(x0, z0, x1, z1, segments=12):
    """SCA_CURVE: half-round trough along X, radius D/2, bottom on the floor."""
    r = (z1 - z0) / 2.0
    cz = (z0 + z1) / 2.0
    verts = []
    for x in (x0, x1):
        for k in range(segments + 1):
            a = math.pi * k / segments
            verts.append((x, cz - r * math.cos(a), r * (1.0 - math.sin(a))))
    faces = [(k, k + 1, segments + 1 + k + 1, segments + 1 + k) for k in range(segments)]
    return verts, faces


def _sca_shape_geometry(shape, x0, z0, x1, z1, w, d, h, typ):
    """Footprint prism for a RE2 SCA shape (metres); None means plain box.

    Shape = Id & 0xF (bio2-ds SCA.H): 0 box, 1-4 diagonal walls, 5 rhombus,
    6 circle, 7/8 oblong cylinders along X/Z, 9 climb, 10 drop, 11 slope,
    12 stairs, 13 curve trough.
    """
    if shape in (1, 2, 3, 4):
        if shape == 1:      # solid on +X/+Z
            pts = [(x0, z1), (x1, z1), (x1, z0)]
        elif shape == 2:    # solid on -X/+Z
            pts = [(x0, z0), (x0, z1), (x1, z1)]
        elif shape == 3:    # solid on +X/-Z
            pts = [(x0, z0), (x1, z0), (x1, z1)]
        else:               # 4: solid on -X/-Z
            pts = [(x0, z0), (x1, z0), (x0, z1)]
        return _prism(pts, 0.0, h)
    if shape == 5:          # HISHI: rhombus through the box edge midpoints
        cx, cz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
        return _prism([(cx, z0), (x1, cz), (cx, z1), (x0, cz)], 0.0, h)
    if shape == 6:          # CIRCLE: cylinder radius W/2 centred in the W box
        r = w / 2.0
        return _prism(_circle_points(x0 + r, z0 + r, r), 0.0, h)
    if shape == 7:          # KOBAN_X: oblong cylinder, long axis X, cap radius D/2
        if w >= d:
            return _prism(_stadium_points_x(x0, z0, x1, z1, d / 2.0), 0.0, h)
        r = w / 2.0
        return _prism(_circle_points(x0 + r, (z0 + z1) / 2.0, r), 0.0, h)
    if shape == 8:          # KOBAN_Z: oblong cylinder, long axis Z, cap radius W/2
        if d >= w:
            return _prism(_stadium_points_z(x0, z0, x1, z1, w / 2.0), 0.0, h)
        r = d / 2.0
        return _prism(_circle_points((x0 + x1) / 2.0, z0 + r, r), 0.0, h)
    if shape == 11:
        return _slope_geometry(x0, z0, x1, z1, h, typ)
    if shape == 13:
        return _curve_geometry(x0, z0, x1, z1)
    return None


def _add_background_plane(coll, cam, image, cut, room_name, rdt_file):
    screen = cut["view_r"] >> 7
    if screen <= 0:
        screen = 208
    dist = 100.0
    w = dist * 320.0 / screen
    h = dist * 240.0 / screen
    verts = [
        (-w / 2.0, -h / 2.0, -dist),
        (w / 2.0, -h / 2.0, -dist),
        (w / 2.0, h / 2.0, -dist),
        (-w / 2.0, h / 2.0, -dist),
    ]
    mesh = bpy.data.meshes.new(f"{room_name}_BG{cut['index']:02d}")
    mesh.from_pydata(verts, [], [(0, 1, 2, 3)])
    mesh.update()
    uv = mesh.uv_layers.new(name="UVMap")
    for loop, co in zip(mesh.loops, [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]):
        uv.data[loop.index].uv = co
    obj = bpy.data.objects.new(f"{room_name}_BG{cut['index']:02d}", mesh)
    coll.objects.link(obj)
    obj.parent = cam
    obj["re2_rdt_background"] = True
    obj["re2_rdt_file"] = rdt_file
    mat = bpy.data.materials.new(f"{room_name}_BG{cut['index']:02d}_MAT")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = image
    tex.interpolation = "Closest"
    tex.extension = "CLIP"
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Strength"].default_value = 1.0
    nt.links.new(tex.outputs["Color"], em.inputs["Color"])
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    obj.data.materials.append(mat)
    return obj


def _keyframe_backgrounds(planes):
    n = len(planes)
    for i, obj in enumerate(planes):
        obj.hide_viewport = i != 0
        obj.hide_render = i != 0
        obj.keyframe_insert("hide_viewport", frame=0)
        obj.keyframe_insert("hide_render", frame=0)
        if i > 0:
            obj.hide_viewport = False
            obj.hide_render = False
            obj.keyframe_insert("hide_viewport", frame=i)
            obj.keyframe_insert("hide_render", frame=i)
            obj.hide_viewport = True
            obj.hide_render = True
            obj.keyframe_insert("hide_viewport", frame=i + 1)
            obj.keyframe_insert("hide_render", frame=i + 1)
        elif n > 1:
            obj.hide_viewport = True
            obj.hide_render = True
            obj.keyframe_insert("hide_viewport", frame=1)
            obj.keyframe_insert("hide_render", frame=1)
    for obj in planes:
        ad = obj.animation_data
        action = ad.action if ad else None
        if action is None:
            continue
        curves = getattr(action, "fcurves", None)
        if curves is None:
            curves = []
            for layer in getattr(action, "layers", []):
                for strip in getattr(layer, "strips", []):
                    for bag in getattr(strip, "channelbags", []):
                        curves.extend(bag.fcurves)
        for fc in curves:
            for kp in fc.keyframe_points:
                kp.interpolation = "CONSTANT"


def add_collision(coll, origin, rdt_data, rdt_file):
    ceiling, records = _sca_records(rdt_data)
    if not records:
        return
    room_name = Path(rdt_file).stem
    min_x = min(r[0] for r in records)
    max_x = max(r[0] + r[2] for r in records)
    min_z = min(r[1] for r in records)
    max_z = max(r[1] + r[3] for r in records)
    top = (-ceiling / 1800.0) if ceiling and ceiling < 0 else 3.0
    if top <= 0:
        top = 3.0
    _add_wire_box(
        coll, origin, f"{room_name}_COL_BOUNDS",
        min_x / 1800.0, min_z / 1800.0, 0.0,
        max_x / 1800.0, max_z / 1800.0, top,
        rdt_file,
    )
    for i, (x, z, w, d, ident, typ, _floor) in enumerate(records):
        nfloor = (typ >> 6) & 0x1F
        height = (typ >> 11) & 0x1F
        h = nfloor + height / 18.0
        if h <= 0.05:
            h = 0.05
        shape = ident & 0x0F
        x0, z0 = x / 1800.0, z / 1800.0
        x1, z1 = (x + w) / 1800.0, (z + d) / 1800.0
        name = f"{room_name}_COL_{i:02d}"
        geom = _sca_shape_geometry(shape, x0, z0, x1, z1, w / 1800.0, d / 1800.0, h, typ)
        if geom is not None:
            verts, faces = geom
            _add_collision_mesh(coll, origin, name, verts, faces, rdt_file)
        else:
            _add_wire_box(coll, origin, name, x0, z0, 0.0, x1, z1, h, rdt_file)

    _set_wireframe_object_color()


def game_to_blender(point, scale, mapping):
    x, y, z = point
    if mapping == "PSX":
        # PSX GTE -> Blender: X right/east, Y down, Z north.
        return Vector((x * scale, z * scale, -y * scale))
    if mapping == "FORWARD":
        return Vector((x * scale, z * scale, y * scale))
    return Vector((x * scale, -z * scale, y * scale))


_PROGRESS_STATE = {"active": False, "factor": 0.0, "text": ""}


def _draw_status_progress(self, context):
    if not _PROGRESS_STATE["active"]:
        return
    row = self.layout.row()
    row.progress(
        factor=_PROGRESS_STATE["factor"],
        text=_PROGRESS_STATE["text"],
    )


def _progress(wm, value, redraw=False, text=None):
    wm.progress_update(value)
    _PROGRESS_STATE["active"] = True
    _PROGRESS_STATE["factor"] = max(0.0, min(1.0, value / 100.0))
    if text is not None:
        _PROGRESS_STATE["text"] = text
        try:
            bpy.context.workspace.status_text_set(text)
        except Exception:
            pass
    if redraw and not bpy.app.background and bpy.context.window is not None:
        try:
            bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)
        except Exception:
            pass


def _progress_end(wm):
    wm.progress_end()
    _PROGRESS_STATE["active"] = False
    try:
        bpy.context.workspace.status_text_set(None)
    except Exception:
        pass
    if not bpy.app.background and bpy.context.window is not None:
        try:
            bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)
        except Exception:
            pass


def _addon_prefs(context):
    entry = context.preferences.addons.get(__name__)
    return entry.preferences if entry else None


# ---------------------------------------------------------------------------
# Room picker: scan a Resident Evil 2 PC folder for ROOM*.RDT files
# ---------------------------------------------------------------------------

_ROOMS = {}
_SCAN = {"source": "", "error": "", "stages": []}
# Last room code / stage the user actually selected (Blender stores operator
# enums as list indices, so they are tracked by code and restored on change).
_SEL = {"stage": "", "room": ""}


def _room_stage(stem):
    if len(stem) < 5:
        return ""
    char = stem[4].upper()
    return f"STAGE{char}" if char in "1234567ABCDEFG" else ""


def _scan_source(source):
    source = str(source) if source else ""
    _ROOMS.clear()
    _SCAN.update({"source": source, "error": "", "stages": []})
    if not source:
        _SCAN["error"] = "set the Resident Evil 2 PC game folder"
        return
    src = Path(source)
    if not src.is_dir():
        _SCAN["error"] = "set the Resident Evil 2 PC game folder (not a file)"
        return
    try:
        for p in sorted(src.rglob("*.rdt")):
            stem = p.stem.upper()
            if not p.is_file() or not stem.startswith("ROOM"):
                continue
            stage = _room_stage(stem)
            if stage and (stage, stem) not in _ROOMS:
                _ROOMS[(stage, stem)] = {"stage": stage, "room": stem, "path": str(p)}
    except OSError as exc:
        _SCAN["error"] = str(exc)
        return
    if not _ROOMS:
        _SCAN["error"] = "no ROOM*.RDT files found (point at the game folder with Pl0/Pl1 Rdt)"
        return
    _SCAN["stages"] = sorted({row["stage"] for row in _ROOMS.values()})


def _filtered_rooms(search, stage=None):
    terms = [t for t in (search or "").lower().split() if t]
    stages = _SCAN.get("stages") or []
    if not stage and stages:
        stage = stages[0]
    items = []
    for row in _ROOMS.values():
        if stage and row["stage"] != stage:
            continue
        hay = f"{row['room']} {row['stage']}".lower()
        if terms and not all(t in hay for t in terms):
            continue
        items.append((row["room"], row["room"], row["stage"]))
    items.sort(key=lambda it: it[0])
    return items


def _stage_items(self, context):
    stages = _SCAN.get("stages") or []
    items = []
    for s in stages:
        ch = s[5:] if len(s) > 5 else ""
        label = f"{s} (alternate)" if ch and ch in "ABCDEFG" else s
        items.append((s, label, f"Stage {ch or s}"))
    return items or [("__none__", "(no stages)", "")]


def _room_items(self, context):
    items = _filtered_rooms(getattr(self, "search", ""), getattr(self, "stage", ""))
    return items or [("__none__", "(no room matches)", "")]


def _select_room(self):
    items = _filtered_rooms(getattr(self, "search", ""), getattr(self, "stage", ""))
    if not items:
        _SEL["room"] = ""
        try:
            self.room = "__none__"
        except Exception:
            pass
        return
    code = _SEL["room"]
    target = code if any(it[0] == code for it in items) else items[0][0]
    _SEL["room"] = target
    if getattr(self, "room", None) != target:
        try:
            self.room = target
        except Exception:
            pass


def _room_changed(self, context):
    value = getattr(self, "room", "")
    if value and value != "__none__":
        _SEL["room"] = value


def _search_changed(self, context):
    _select_room(self)


def _stage_changed(self, context):
    value = getattr(self, "stage", "")
    if value and value != "__none__":
        _SEL["stage"] = value
    _select_room(self)


def _pick_stage(self):
    stages = _SCAN.get("stages") or []
    if stages:
        target = _SEL["stage"] if _SEL["stage"] in stages else stages[0]
        _SEL["stage"] = target
    else:
        target = "__none__"
    if getattr(self, "stage", None) != target:
        try:
            self.stage = target
        except Exception:
            pass


def _source_changed(self, context):
    _scan_source(bpy.path.abspath(self.source) if self.source else "")
    _pick_stage(self)
    _select_room(self)


def _ensure_source(self):
    source = bpy.path.abspath(self.source) if self.source else ""
    if source != _SCAN["source"] or (not _ROOMS and not _SCAN["error"]):
        _source_changed(self, None)
    return source


class RE2_OT_import_room(bpy.types.Operator):
    bl_idname = "import_scene.re2_room"
    bl_label = "Import Resident Evil 2 Room"
    bl_description = "Pick a Resident Evil 2 room from the PC game folder (RDT cameras, RoomCut backgrounds and collision)"
    bl_options = {"REGISTER", "UNDO"}

    source: StringProperty(
        name="Game Folder",
        subtype="DIR_PATH",
        description="Resident Evil 2 PC game folder (with Pl0/Pl1 Rdt and Common/bin/roomcut.bin)",
        update=_source_changed,
    )
    stage: EnumProperty(name="Stage", items=_stage_items, description="Stage to list rooms from",
                        update=_stage_changed)
    search: StringProperty(
        name="Search",
        description="Filter the Room list by room name or stage (words are matched in any order)",
        options={"TEXTEDIT_UPDATE"},
        update=_search_changed,
    )
    room: EnumProperty(name="Room", items=_room_items, description="Room to import",
                       update=_room_changed)
    import_backgrounds: BoolProperty(name="Import Backgrounds", default=True)
    import_collision: BoolProperty(name="Import Collision", default=True)
    import_object_models: BoolProperty(name="Import MD1 Object Models", default=True)
    create_markers: BoolProperty(name="Create Camera Markers", default=True)
    create_origin: BoolProperty(
        name="Create Room Origin",
        description="Parent the room's cameras, collision and models to a ROOMxxx_ORIGIN empty "
                    "so the whole room can be moved as one object",
        default=False,
    )

    def invoke(self, context, event):
        addon = _addon_prefs(context)
        if not self.source and addon and addon.source_folder:
            self.source = addon.source_folder
        _ensure_source(self)
        _pick_stage(self)
        _select_room(self)
        return context.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "source", text="Game Folder")
        if _SCAN["error"]:
            layout.label(text=_SCAN["error"], icon="ERROR")
        elif not _ROOMS:
            layout.label(text="Set the Resident Evil 2 PC game folder", icon="INFO")
        stages = _SCAN.get("stages") or []
        row = layout.row()
        row.enabled = len(stages) > 1
        row.prop(self, "stage", text="Stage")
        layout.prop(self, "search", text="Search", icon="VIEWZOOM")
        layout.prop(self, "room", text="Room")
        info = _ROOMS.get((getattr(self, "stage", ""), getattr(self, "room", "")))
        if info:
            layout.label(text=f"{info['room']}  -  {info['stage']}")
        else:
            layout.label(text="No room selected", icon="INFO")
        col = layout.column(align=True)
        col.prop(self, "import_backgrounds")
        col.prop(self, "import_collision")
        col.prop(self, "import_object_models")
        col.prop(self, "create_markers")
        col.prop(self, "create_origin")

    def execute(self, context):
        _ensure_source(self)
        if _SCAN["error"]:
            self.report({"ERROR"}, _SCAN["error"])
            return {"CANCELLED"}
        row = _ROOMS.get((getattr(self, "stage", ""), getattr(self, "room", "")))
        if row is None:
            self.report({"ERROR"}, "No room selected")
            return {"CANCELLED"}
        prefs = _addon_prefs(context)
        if prefs is not None and prefs.source_folder != self.source:
            prefs.source_folder = self.source
        try:
            result = bpy.ops.import_scene.re2_rdt_cameras(
                "EXEC_DEFAULT",
                filepath=str(row["path"]),
                import_all_in_folder=False,
                import_backgrounds=self.import_backgrounds,
                import_collision=self.import_collision,
                import_object_models=self.import_object_models,
                create_markers=self.create_markers,
                create_origin=self.create_origin,
            )
        except RuntimeError as exc:
            self.report({"ERROR"}, f"{row['room']}: {exc}")
            return {"CANCELLED"}
        if "FINISHED" not in result:
            return {"CANCELLED"}
        return {"FINISHED"}


class RE2_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    background_folder: StringProperty(
        name="Background Folder",
        subtype="DIR_PATH",
        description="Folder for extracted background PNGs; leave empty to use the system temp folder",
    )
    source_folder: StringProperty(
        name="Game Folder",
        subtype="DIR_PATH",
        description="Resident Evil 2 PC game folder (with Pl0/Pl1 Rdt and Common/bin/roomcut.bin) "
                    "used by the Import Room picker",
    )
    pack_backgrounds: BoolProperty(
        name="Pack Textures into .blend",
        description="Embed background and model images in the .blend so it does not depend on the PNG files",
        default=True,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "source_folder")
        layout.prop(self, "background_folder")
        layout.prop(self, "pack_backgrounds")
        layout.label(text="Leave the folder empty to use the system temp folder.", icon="INFO")


def get_collection(name, parent):
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
        parent.children.link(coll)
    elif coll.name not in parent.children:
        parent.children.link(coll)
    return coll


def clear_room_objects(path):
    full = str(path)
    for obj in list(bpy.data.objects):
        if obj.get("re2_rdt_file") == full and (
            obj.get("re2_rdt_camera")
            or obj.get("re2_rdt_focus")
            or obj.get("re2_rdt_room_origin")
            or obj.get("re2_rdt_collision")
            or obj.get("re2_rdt_background")
            or obj.get("re2_rdt_model")
        ):
            bpy.data.objects.remove(obj, do_unlink=True)


class IMPORT_SCENE_OT_re2_rdt_cameras(bpy.types.Operator, ImportHelper):
    bl_idname = "import_scene.re2_rdt_cameras"
    bl_label = "Import RE2 RDT Cameras"
    bl_description = "Import Resident Evil 2 RDT cameras, RoomCut backgrounds and collision"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".RDT"
    filter_glob: StringProperty(default="*.RDT;*.rdt", options={"HIDDEN"})
    directory: StringProperty(name="Directory", subtype="DIR_PATH")
    files: CollectionProperty(name="File Path", type=OperatorFileListElement)

    axis_mapping: EnumProperty(
        name="Axis Mapping",
        description="How game axes map to Blender",
        items=[
            (
                "PSX",
                "PSX (X, Z, -Y)",
                "Correct PSX GTE axes: X east, Z north, -Y up; derived from the game data",
            ),
            ("FORWARD", "X, Z, Y", "Game -Y becomes Blender +Z"),
            ("BACK", "X, -Z, Y", "Game +Y becomes Blender +Z"),
        ],
        default="PSX",
    )
    import_all_in_folder: BoolProperty(
        name="Import All RDTs in This Folder",
        description="Recursively import every RDT in the current folder instead of only the selected file(s)",
        default=False,
    )
    create_markers: BoolProperty(
        name="Create Camera Markers",
        description="For a single-room import, add one timeline marker per cut bound to its camera",
        default=True,
    )
    import_backgrounds: BoolProperty(
        name="Import Backgrounds",
        description="For a single-room import, load the camera backgrounds from roomcut.bin",
        default=True,
    )
    import_collision: BoolProperty(
        name="Import Collision",
        description="For a single-room import, build SCA collision wireframes",
        default=True,
    )
    import_object_models: BoolProperty(
        name="Import MD1 Object Models",
        description="For a single-room import, import the room's MD1/TIM object models (statues, props)",
        default=True,
    )
    create_origin: BoolProperty(
        name="Create Room Origin",
        description="Parent the room's cameras, collision and models to a ROOMxxx_ORIGIN empty "
                    "so the whole room can be moved as one object",
        default=False,
    )

    def execute(self, context):
        if self.import_all_in_folder:
            folder = Path(self.directory) if self.directory else Path(self.filepath).parent
            paths = sorted(p for p in folder.rglob("*") if p.suffix.lower() == ".rdt")
        else:
            paths = []
            if self.files:
                paths = [Path(self.directory) / f.name for f in self.files]
            elif self.filepath:
                paths = [Path(self.filepath)]

        paths = list(dict.fromkeys(p.resolve() for p in paths))
        if not paths:
            self.report({"ERROR"}, "No RDT files selected")
            return {"CANCELLED"}

        single_room = len(paths) == 1
        roomcut_path = find_roomcut(paths[0]) if single_room else None
        prefs = _addon_prefs(context)
        background_folder = prefs.background_folder if prefs else ""
        pack_backgrounds = prefs.pack_backgrounds if prefs else True
        if background_folder:
            cache_dir = Path(bpy.path.abspath(background_folder))
        else:
            cache_dir = Path(tempfile.gettempdir()) / "re2_roomcut"
        cameras_coll = get_collection(CAMERAS_COLLECTION, context.scene.collection)
        collisions_coll = get_collection(COLLISIONS_COLLECTION, context.scene.collection)
        if "re2_collision_mode" not in collisions_coll:
            collisions_coll["re2_collision_mode"] = "WIRE"
            collisions_coll.hide_render = True
        backgrounds_coll = get_collection(BACKGROUNDS_COLLECTION, context.scene.collection)
        models_coll = get_collection(MODELS_COLLECTION, context.scene.collection)
        imported = 0
        skipped = []
        first_camera = None
        room_cameras = []
        background_planes = []
        wm = context.window_manager
        wm.progress_begin(0, 100)
        _progress(wm, 0, True, "Importing RDT...")
        batch_step = max(1, len(paths) // 20)

        for path_i, path in enumerate(paths):
            try:
                cuts = read_cuts(path)
                rdt_data = path.read_bytes()
            except (OSError, ValueError, struct.error) as exc:
                skipped.append(f"{path.name}: {exc}")
                continue

            room_name = path.stem
            # Remove markers bound to this room's old cameras before deleting them.
            for marker in list(context.scene.timeline_markers):
                if marker.camera and marker.camera.get("re2_rdt_file") == str(path):
                    context.scene.timeline_markers.remove(marker)
            clear_room_objects(path)
            room_cameras = []
            background_planes = []

            origin = None
            if self.create_origin:
                origin = bpy.data.objects.new(f"{room_name}_ORIGIN", None)
                origin.empty_display_type = "PLAIN_AXES"
                origin.empty_display_size = 1.0
                origin["re2_rdt_room_origin"] = True
                origin["re2_rdt_file"] = str(path)
                cameras_coll.objects.link(origin)

            if single_room and self.import_collision:
                try:
                    add_collision(collisions_coll, origin, rdt_data, str(path))
                    if _collision_mode(collisions_coll) == "WIREFRAME":
                        _apply_collision_mode(collisions_coll, "WIREFRAME")
                except Exception as exc:
                    skipped.append(f"{path.name} collision: {exc}")

            if single_room:
                self.report({"INFO"}, f"Importing {room_name}...")
            for cut_i, cut in enumerate(cuts):
                index = cut["index"]
                pos = game_to_blender(cut["pos"], GAME_SCALE, self.axis_mapping)
                focus = game_to_blender(cut["focus"], GAME_SCALE, self.axis_mapping)

                if single_room:
                    cam_name = f"Camera.{index:02d}"
                    focus_name = f"{index:02d}"
                else:
                    cam_name = f"{room_name}_Camera.{index:02d}"
                    focus_name = f"{room_name}_{index:02d}"

                focus_obj = bpy.data.objects.new(focus_name, None)
                focus_obj.empty_display_type = "PLAIN_AXES"
                focus_obj.empty_display_size = 0.5
                focus_obj["re2_rdt_focus"] = True
                focus_obj["re2_cut"] = index
                focus_obj["re2_focus_game"] = list(cut["focus"])
                focus_obj["re2_rdt_file"] = str(path)
                cameras_coll.objects.link(focus_obj)
                if origin is not None:
                    focus_obj.parent = origin
                    focus_obj.matrix_parent_inverse = origin.matrix_world.inverted()
                focus_obj.location = focus

                cam_data = bpy.data.cameras.new(cam_name)
                cam = bpy.data.objects.new(cam_name, cam_data)
                cameras_coll.objects.link(cam)
                if first_camera is None:
                    first_camera = cam
                room_cameras.append(cam)
                if origin is not None:
                    cam.parent = origin
                    cam.matrix_parent_inverse = origin.matrix_world.inverted()
                cam.location = pos
                cam.show_name = True

                track = cam.constraints.new("TRACK_TO")
                track.target = focus_obj
                track.track_axis = "TRACK_NEGATIVE_Z"
                track.up_axis = "UP_Y"

                cam_data.sensor_fit = "HORIZONTAL"
                screen_dist = cut["view_r"] >> 7
                if screen_dist > 0:
                    cam_data.angle = 2.0 * math.atan(160.0 / screen_dist)
                cam_data.clip_start = 0.1
                cam_data.clip_end = 1000.0

                cam["re2_rdt_camera"] = True
                cam["re2_cut"] = index
                cam["re2_view_r"] = cut["view_r"]
                cam["re2_sprite_ofs"] = cut["sprite"]
                cam["re2_focus_game"] = list(cut["focus"])
                cam["re2_rdt_file"] = str(path)

                if single_room and self.import_backgrounds and roomcut_path:
                    try:
                        png = make_background(path, roomcut_path, index, cache_dir)
                        if png:
                            img = bpy.data.images.load(str(png), check_existing=True)
                            img.name = f"{room_name}_CUT{index:02d}_BG"
                            if pack_backgrounds and img.packed_file is None:
                                img.pack()
                            cam_bg = cam_data.background_images.new()
                            cam_bg.image = img
                            cam_bg.alpha = 1.0
                            cam_bg.display_depth = "BACK"
                            background_planes.append(
                                _add_background_plane(
                                    backgrounds_coll, cam, img, cut, room_name, str(path)
                                )
                            )
                        else:
                            cam["re2_no_background"] = True
                            skipped.append(
                                f"{path.name} cut {index}: no RoomCut background"
                            )
                    except Exception as exc:
                        skipped.append(f"{path.name} background {index}: {exc}")

                if single_room:
                    camera_text = f"{room_name}: camera {cut_i + 1}/{len(cuts)}"
                    _progress(
                        wm,
                        5 + int(95 * (cut_i + 1) / max(1, len(cuts))),
                        True,
                        camera_text,
                    )
                    self.report({"INFO"}, camera_text)

            if single_room and self.import_object_models:
                try:
                    import_object_models(
                        models_coll,
                        origin,
                        path,
                        rdt_data,
                        cache_dir,
                        pack_backgrounds,
                    )
                except Exception as exc:
                    skipped.append(f"{path.name} models: {exc}")

            imported += 1
            if not single_room and (
                path_i % batch_step == 0 or path_i + 1 == len(paths)
            ):
                batch_text = f"Importing {path.name} ({path_i + 1}/{len(paths)})"
                _progress(
                    wm,
                    int(100 * (path_i + 1) / len(paths)),
                    True,
                    batch_text,
                )
                self.report({"INFO"}, batch_text)

        _progress_end(wm)
        context.view_layer.update()

        if single_room and self.import_backgrounds:
            scene = context.scene
            scene.render.resolution_x = 320
            scene.render.resolution_y = 240
            scene.render.resolution_percentage = 100
            scene.render.pixel_aspect_x = 1.0
            scene.render.pixel_aspect_y = 1.0
            scene.render.film_transparent = False

        if first_camera is not None and context.scene.camera is None:
            context.scene.camera = first_camera

        if single_room and self.create_markers and room_cameras:
            scene = context.scene
            for marker in list(scene.timeline_markers):
                if (marker.camera and marker.camera.get("re2_rdt_camera")) or (
                    marker.camera is None and marker.name.startswith("F_")
                ):
                    scene.timeline_markers.remove(marker)
            for cam in room_cameras:
                cut_no = int(cam["re2_cut"])
                marker = scene.timeline_markers.new(f"F_{cut_no:02d}", frame=cut_no)
                marker.camera = cam
            scene.frame_start = 0
            if scene.frame_end < len(room_cameras) - 1:
                scene.frame_end = len(room_cameras) - 1
            scene.frame_current = 0
            scene.camera = room_cameras[0]
            if background_planes:
                _keyframe_backgrounds(background_planes)

        message = f"Imported {imported} RDT(s)"
        if skipped:
            message += f", skipped {len(skipped)}"
            for line in skipped[:10]:
                self.report({"WARNING"}, line)
        self.report({"INFO"}, message)
        return {"FINISHED"}


class RE2_OT_toggle_backgrounds(bpy.types.Operator):
    bl_idname = "re2.toggle_backgrounds"
    bl_label = "Toggle Background Mode"
    bl_description = "Switch between background planes and camera background images"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        coll = bpy.data.collections.get(BACKGROUNDS_COLLECTION)
        cams = [o for o in bpy.data.objects if o.get("re2_rdt_camera")]
        if coll is None or not any(o.get("re2_rdt_background") for o in coll.objects):
            self.report({"WARNING"}, "No RE2 background planes in the scene")
            return {"CANCELLED"}
        if not cams:
            self.report({"WARNING"}, "No RE2 cameras in the scene")
            return {"CANCELLED"}
        planes_visible = not coll.hide_viewport
        coll.hide_viewport = planes_visible
        for cam in cams:
            cam.data.show_background_images = planes_visible
            for bg in cam.data.background_images:
                bg.show_background_image = planes_visible
        self.report(
            {"INFO"},
            "Camera background images" if planes_visible else "Background planes",
        )
        if context.screen:
            for area in context.screen.areas:
                area.tag_redraw()
        return {"FINISHED"}


class RE2_OT_toggle_collision_style(bpy.types.Operator):
    bl_idname = "re2.toggle_collision_style"
    bl_label = "Toggle Collision Style"
    bl_description = "Switch collision display between wireframe modifier and wire display"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        coll = bpy.data.collections.get(COLLISIONS_COLLECTION)
        if coll is None or not any(obj.get("re2_rdt_collision") for obj in coll.objects):
            self.report({"WARNING"}, "No RE2 collisions in the scene")
            return {"CANCELLED"}
        current = _collision_mode(coll)
        new_mode = "WIREFRAME" if current == "WIRE" else "WIRE"
        _apply_collision_mode(coll, new_mode)
        self.report(
            {"INFO"},
            "Collisions: "
            + (
                "wireframe modifier + material"
                if new_mode == "WIREFRAME"
                else "wire display"
            ),
        )
        if context.screen:
            for area in context.screen.areas:
                area.tag_redraw()
        return {"FINISHED"}


class RE2_OT_toggle_collection(bpy.types.Operator):
    bl_idname = "re2.toggle_collection"
    bl_label = "Toggle Collection Visibility"
    bl_description = "Toggle this collection in the viewport or render"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    collection: StringProperty(name="Collection")
    mode: StringProperty(name="Mode", default="VIEW")

    def execute(self, context):
        coll = bpy.data.collections.get(self.collection)
        if coll is None:
            self.report({"WARNING"}, f"Collection not found: {self.collection}")
            return {"CANCELLED"}
        if self.mode == "RENDER":
            coll.hide_render = not coll.hide_render
        else:
            coll.hide_viewport = not coll.hide_viewport
        return {"FINISHED"}


class RE2_PT_rdt_tools(bpy.types.Panel):
    bl_label = "RE2 RDT"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "RE2 RDT"

    def draw(self, context):
        layout = self.layout
        layout.operator(RE2_OT_import_room.bl_idname, text="Import Room...", icon="IMPORT")
        for name in (
            BACKGROUNDS_COLLECTION,
            COLLISIONS_COLLECTION,
            MODELS_COLLECTION,
            CAMERAS_COLLECTION,
        ):
            coll = bpy.data.collections.get(name)
            if coll is None:
                continue
            box = layout.box()
            row = box.row(align=True)
            row.label(text=name)
            view = row.operator(
                "re2.toggle_collection", text="", emboss=False,
                icon="RESTRICT_VIEW_OFF" if not coll.hide_viewport else "RESTRICT_VIEW_ON")
            view.collection = coll.name
            view.mode = "VIEW"
            render = row.operator(
                "re2.toggle_collection", text="", emboss=False,
                icon="RESTRICT_RENDER_OFF" if not coll.hide_render else "RESTRICT_RENDER_ON")
            render.collection = coll.name
            render.mode = "RENDER"
            if name == BACKGROUNDS_COLLECTION:
                box.operator(
                    RE2_OT_toggle_backgrounds.bl_idname,
                    text="Toggle Background Mode",
                )
            if name == COLLISIONS_COLLECTION:
                mode = _collision_mode(coll)
                label = (
                    "Use Wire Display"
                    if mode == "WIREFRAME"
                    else "Use Wireframe Modifier"
                )
                box.operator(RE2_OT_toggle_collision_style.bl_idname, text=label)
        entry = context.preferences.addons.get(__name__)
        if entry:
            prefs = entry.preferences
            box = layout.box()
            box.label(text="Game Folder / Background Storage")
            box.prop(prefs, "source_folder")
            box.prop(prefs, "background_folder")
            box.prop(prefs, "pack_backgrounds")


def menu_func_import(self, context):
    self.layout.operator(RE2_OT_import_room.bl_idname, text="Resident Evil 2 Room...")


def register():
    bpy.utils.register_class(RE2_AddonPreferences)
    bpy.utils.register_class(RE2_OT_import_room)
    bpy.utils.register_class(IMPORT_SCENE_OT_re2_rdt_cameras)
    bpy.utils.register_class(RE2_OT_toggle_backgrounds)
    bpy.utils.register_class(RE2_OT_toggle_collision_style)
    bpy.utils.register_class(RE2_OT_toggle_collection)
    bpy.utils.register_class(RE2_PT_rdt_tools)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)
    bpy.types.STATUSBAR_HT_header.append(_draw_status_progress)


def unregister():
    bpy.types.STATUSBAR_HT_header.remove(_draw_status_progress)
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    bpy.utils.unregister_class(RE2_PT_rdt_tools)
    bpy.utils.unregister_class(RE2_OT_toggle_collection)
    bpy.utils.unregister_class(RE2_OT_toggle_collision_style)
    bpy.utils.unregister_class(RE2_OT_toggle_backgrounds)
    bpy.utils.unregister_class(IMPORT_SCENE_OT_re2_rdt_cameras)
    bpy.utils.unregister_class(RE2_OT_import_room)
    bpy.utils.unregister_class(RE2_AddonPreferences)


if __name__ == "__main__":
    register()
