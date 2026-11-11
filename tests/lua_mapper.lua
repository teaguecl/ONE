-- SPDX-License-Identifier: GPL-2.0-or-later
-- Copyright (C) 1999-2026 Chris Teague
-- Part of ONE, a NES emulator: GPL, version 2 or later (see LICENSE).
-- ctest lua_mapper: emu.getPrgMap(), emu.getChrMap(), and where a write callback is in time (the PPU position and the cycle
-- counter are those of the write's own bus cycle, not of the start of the instruction). Prints "lua_mapper: PASS" and stops
-- with exit code 0, or prints what failed (exit code 1). Runs on any mapper (tests/mmc1/mmc1.nes, tests/mmc3fs/mmc3fs.nes).
local failures = 0
local function check(condition, what)
  if not condition then
    failures = failures + 1
    print("lua_mapper: FAIL " .. what)
  end
end

-- the bus cycle of the write within its instruction, counted from the opcode fetch, for a few store instructions
local write_cycle = { [0x85] = 2, [0x86] = 2, [0x84] = 2, -- STA / STX / STY zero page
                      [0x8D] = 3, [0x8E] = 3, [0x8C] = 3, -- absolute
                      [0x9D] = 4, [0x99] = 4 }            -- absolute,X / ,Y (the dummy read comes first)
local exec_cycles, exec_dot, exec_op = 0, 0, 0
local checked = {}
local function dot() local s = emu.getState(); local line = s["ppu.scanline"]; if line < 0 then line = 261 end
  return line * 341 + s["ppu.cycle"], s["cpu.cycleCount"] end
emu.addMemoryCallback(function(address)
  exec_dot, exec_cycles = dot()
  exec_op = emu.read(address, emu.memType.nesMemory)
end, emu.callbackType.exec, 0x0000, 0xFFFF)
emu.addMemoryCallback(function(address)
  local expected = write_cycle[exec_op]
  if address >= 0x0100 and address <= 0x01FF then expected = nil end -- (the pushes of an interrupt: no instruction)
  if expected then
    local write_dot, write_cycles = dot()
    local frame_dots = 262 * 341
    local dots = (write_dot - exec_dot) % frame_dots -- (an odd frame skips the last dot of line 261: the coordinates then jump by one more)
    local cycles = write_cycles - exec_cycles
    local key = exec_op
    checked[key] = (checked[key] or 0) + 1
    if cycles ~= expected or (dots ~= 3 * expected and dots ~= 3 * expected + 1) then
      check(false, string.format("write at %04X by opcode %02X: %d cycles, %d dots after the opcode fetch (%d, %d expected)",
        address, exec_op, cycles, dots, expected, 3 * expected))
    end
  end
end, emu.callbackType.write, 0x0000, 0xFFFF)

local frame = 0
emu.addEventCallback(function()
  frame = frame + 1
  if frame == 40 then
    -- the PRG map: 4 windows; what the CPU reads there is the PRG-ROM byte at the offset
    local prg = emu.getPrgMap()
    check(#prg == 4, "getPrgMap entries: " .. #prg)
    for i, w in ipairs(prg) do
      check(w.address == 0x8000 + (i - 1) * 0x2000, "PRG window " .. i .. " address " .. tostring(w.address))
      check(w.offset >= 0, "PRG window " .. i .. " offset " .. tostring(w.offset))
      if w.offset >= 0 then
        for _, k in ipairs({ 0, 1, 0x155, 0x1FFF }) do
          check(emu.read(w.address + k, emu.memType.nesMemory) == emu.read(w.offset + k, emu.memType.nesPrgRom),
            string.format("PRG window %d byte %04X differs from the ROM at %X", i, w.address + k, w.offset + k))
        end
      end
    end
    -- the CHR map: 8 pages; what the PPU reads there is the CHR byte at the offset
    local chr = emu.getChrMap()
    check(#chr == 8, "getChrMap entries: " .. #chr)
    local info = emu.getRomInfo()
    for i, p in ipairs(chr) do
      check(p.address == (i - 1) * 0x400, "CHR page " .. i .. " address " .. tostring(p.address))
      check(type(p.isRam) == "boolean", "CHR page " .. i .. " isRam")
      check(p.offset >= 0, "CHR page " .. i .. " offset " .. tostring(p.offset))
      if p.offset >= 0 then
        local memType = p.isRam and emu.memType.nesChrRam or emu.memType.nesChrRom
        for _, k in ipairs({ 0, 1, 0x155, 0x3FF }) do
          check(emu.read(p.address + k, emu.memType.nesPpuMemory) == emu.read(p.offset + k, memType),
            string.format("CHR page %d byte %04X differs from the CHR at %X", i, p.address + k, p.offset + k))
        end
      end
    end
  elseif frame == 60 then
    check((checked[0x8D] or 0) > 0 or (checked[0x85] or 0) > 0, "no store instruction was checked")
    if failures == 0 then
      print("lua_mapper: PASS")
      emu.stop(0)
    else
      emu.stop(1)
    end
  end
end, emu.eventType.endFrame)
