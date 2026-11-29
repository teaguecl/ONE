/*
  SPDX-License-Identifier: GPL-2.0-or-later
  ONE NES emulator
  Copyright (C) 1999-2026 Chris Teague

  ONE is free software; you can redistribute it and/or modify
  it under the terms of the GNU General Public License as published by
  the Free Software Foundation; either version 2 of the License, or
  (at your option) any later version.

  ONE is distributed in the hope that it will be useful,
  but WITHOUT ANY WARRANTY; without even the implied warranty of
  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
  GNU General Public License for more details.

  You should have received a copy of the GNU General Public License
  along with ONE; if not, see <https://www.gnu.org/licenses/>.
*/

/* The RAMBO-1 mapper (src/mappers/mapper_rambo1.c, linked as it is) driven by a bus stimulus, one line per M2 cycle, the
 * format of the research repo's Verilog testbench (hdl/tb_rambo1.v):
 *
 *     KIND ADDR DATA A12 A10 A11        (KIND: W write, R read, I idle; ADDR hex 16 bit, DATA hex 8 bit, A12 A10 A11 0/1)
 *
 * and prints, after the cycle:  IRQ_N PRG_BANK CHR_BANK CIRAM_A10   (hex, like the pins of the chip)
 *
 *   rambo1_harness [-l SEED] < stimulus
 *
 * Without -l the PPU reports every A12 edge in the cycle it happens in. With -l SEED it works as in PPU catch-up: the edges
 * are held back, and given to the mapper only when a write comes or when the mapper's a12_rises_to_irq() says the next rise
 * might matter (or, at random, earlier), and the mapper is asked in the way the PPU does it. The output must be the same.
 * PRG ROM byte = its 8 KB bank number, CHR ROM byte = its 1 KB bank number: a read gives the bank. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ines.h"
#include "log.h"
#include "mapper.h"
#include "mapper_rambo1.h"
#include "savestate.h"

// --- what the mapper needs from the rest of the emulator -----------------------------------------------------------
uint8_t log_levels[LOG_CATEGORIES];
static bool irq_line = false;
static uint64_t dot_now = 0;

void log_write(log_category category, log_level level, const char *format, ...)
{
    (void)category;
    (void)level;
    (void)format;
}
uint8_t cpu_get_open_bus(void)
{
    return 0xFF;
}
void cpu_irq_request(bool request, uint8_t mask)
{
    (void)mask;
    irq_line = request;
}
uint64_t ppu_dot_now(void)
{
    return dot_now;
}
uint32_t ppu_dots_skipped(void)
{
    return 0;
}
void state_bytes(state_io *io, const char *name, void *data, size_t size)
{
    (void)io;
    (void)name;
    (void)data;
    (void)size;
}
bool state_loading(const state_io *io)
{
    (void)io;
    return false;
}

// --- the PPU's side ---------------------------------------------------------------------------------------------------
typedef struct {
    bool high;
    uint64_t dot;
} edge;
static edge pending[4096];
static unsigned n_pending = 0;
static unsigned pending_rises = 0;
static mapper_info_t info;

static void deliver(void)
{
    for (unsigned i = 0; i < n_pending; i++) {
        info.ppu_a12(pending[i].high, pending[i].dot);
    }
    n_pending = 0;
    pending_rises = 0;
}

static uint32_t rng_state = 1;
static uint32_t rnd(void)
{
    rng_state = rng_state * 1664525u + 1013904223u;
    return rng_state >> 8;
}

int main(int argc, char **argv)
{
    bool lazy = false;
    if (argc == 3 && strcmp(argv[1], "-l") == 0) {
        lazy = true;
        rng_state = (uint32_t)strtoul(argv[2], NULL, 10) * 2654435761u + 1;
    } else if (argc != 1) {
        fprintf(stderr, "usage: %s [-l SEED] < stimulus\n", argv[0]);
        return 2;
    }
    ines_data rom;
    memset(&rom, 0, sizeof(rom));
    rom.header.prg_16kb_banks = 16; // 256 KB: 32 banks of 8 KB
    rom.header.chr_8kb_banks = 32;  // 256 KB: 256 banks of 1 KB
    rom.prg_rom = malloc(16 * 16384);
    rom.chr_rom = malloc(32 * 8192);
    for (unsigned i = 0; i < 16 * 16384; i++) {
        rom.prg_rom[i] = (uint8_t)(i >> 13);
    }
    for (unsigned i = 0; i < 32 * 8192; i++) {
        rom.chr_rom[i] = (uint8_t)(i >> 10);
    }
    memset(&info, 0, sizeof(info));
    if (!mapper_rambo1_init_ines(&rom, &info)) {
        return 1;
    }

    char kind;
    unsigned addr, data, a12, a10, a11;
    bool level = false; // A12 as the PPU has it
    uint64_t cycle = 0;
    while (scanf(" %c %x %x %u %u %u", &kind, &addr, &data, &a12, &a10, &a11) == 6) {
        if (kind == 'W') { // a mapper write: the PPU is brought to where the CPU is first (the edges before this cycle)
            deliver();
            dot_now = 3 * cycle;
            info.write_prg((uint16_t)addr, (uint8_t)data);
        }
        if ((bool)a12 != level) { // the PPU's edge at the start of this cycle: the first tick that sees it is this one
            level = (bool)a12;
            pending[n_pending].high = level;
            pending[n_pending].dot = 3 * cycle;
            n_pending++;
            pending_rises += level ? 1u : 0u;
        }
        if (!lazy) {
            deliver();
        } else {
            const uint32_t rises = info.a12_rises_to_irq();
            // the PPU may stay behind while the rises it owes cannot bring the counter to 0 (one more is the margin)
            if (n_pending > 0 && ((uint64_t)pending_rises + 1 >= rises || n_pending > 4000 || (rnd() & 7) == 0)) {
                deliver();
            }
        }
        info.cpu_tick();
        const unsigned pa = (a10 << 10) | (a11 << 11) | (a12 << 12);
        printf("%d %x %x %d\n", irq_line ? 0 : 1, info.read_prg((uint16_t)(addr | 0x8000)), info.read_chr((uint16_t)pa),
               (info.get_ciram_addr((uint16_t)pa) >> 10) & 1);
        cycle++;
    }
    info.deinit();
    free(rom.prg_rom);
    free(rom.chr_rom);
    return 0;
}
