"""Compile allocator regressions and execute native ARM rounding emissions.

Requires macOS, clang++, and the pinned upstream git object in
X87SIDECAR_SOURCE (defaults to the prepared release source). All patching and
compiler outputs stay in a temporary archive checkout; prepared files are unused.
Run with: python3 -m unittest discover -s tests -p test_x87_patch.py -v
Set X87SIDECAR_BUILD_PROOF=1 to also CMake-build a pristine patched sidecar
and run the standalone translator matrix. This never starts Wine.
"""

import json
import os
import platform
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
REVISION = "052944fc613e187f5e238bfa362b411787045d6b"
PATCHES = sorted((ROOT / "patches/x87sidecar").glob("*.patch"))

HARNESS = r"""
#include <algorithm>
#include <bit>
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <thread>
#include <vector>
#include <pthread.h>
#include <sys/mman.h>
#include <sys/sysctl.h>
#include <libkern/OSCacheControl.h>

#include "rosetta_core/Register.h"
#include "rosetta_core/ThreadContextOffsets.h"
#include "rosetta_core/TranslationResult.h"
#include "rosetta_core/X87IR.h"
#include "rosetta_core/X87Precision.hpp"
#include "rosetta_core/AssemblerHelpers.hpp"
#include "rosetta_core/TranslatorX87.h"
#include "rosetta_core/IRInstr.h"
#include "rosetta_core/Opcode.h"

// The standalone emitter uses the identity opcode mapping, without a loader.
uint64_t rosetta_core_runtime_version() { return 0x16f0200000000ULL; }

// Delegate allocation to upstream, observing its real mask high-water mark.
int observed_peak;
uint32_t initial_mask;
int x87_test_alloc_free_fpr(TranslationResult&);
int alloc_free_fpr(TranslationResult& result) {
    int reg = x87_test_alloc_free_fpr(result);
    observed_peak = std::max(observed_peak,
                            std::popcount(initial_mask & ~result.free_fpr_mask));
    return reg;
}

void check(X87IR::Context ctx, int expected, int arithmetic_node) {
    using namespace X87IR;
    for (int budget = 0; budget <= 8; ++budget) {
        int over = -2;
        assert(peak_live_fprs(ctx, budget, &over) == expected);
        // These cases start with one or two distinct constants, then arithmetic.
        int expected_over = budget >= expected ? -1 :
                            budget < arithmetic_node ? budget : arithmetic_node;
        assert(over == expected_over);
    }
    assert(peak_live_fprs(ctx, 8, nullptr) == expected);

    // Clamp the actual allocator, not just the estimator's admission budget.
    initial_mask = 0;
    uint32_t available = kFprScratchMask;
    for (int i = 0; i < expected; ++i) {
        uint32_t bit = available & -available;
        assert(bit);
        initial_mask |= bit;
        available &= ~bit;
    }
    ThreadContextOffsets offsets{};
    std::vector<uint32_t> code(16384);
    TranslationResult result{};
    result.insn_buf.data = code.data();
    result.insn_buf.end_cap = code.size() * sizeof(uint32_t);
    result.free_gpr_mask = kGprScratchMask;
    result.free_fpr_mask = initial_mask;
    result.thread_context_offsets = &offsets;
    result.x87_cache.run_remaining = 1;
    observed_peak = 0;
    lower(ctx, &result);
    assert(result.insn_buf.end > 0);
    assert(observed_peak == expected);
    assert(result.free_fpr_mask == initial_mask);
}

void numeric() {
    // AAPCS wrapper saves the translator's callee-saved scratch registers.
    // Its state capture is emitted adjacent to the helper, before C can change flags.
    void* memory = mmap(nullptr, 16384, PROT_READ | PROT_WRITE | PROT_EXEC,
                        MAP_PRIVATE | MAP_ANON | MAP_JIT, -1, 0);
    assert(memory != MAP_FAILED);
    int cases = 0;
    for (bool store : {false, true}) {
        pthread_jit_write_protect_np(0);
        TranslationResult result{};
        auto& b = result.insn_buf;
        b.data = static_cast<uint32_t*>(memory);
        b.end_cap = 16384;
        result.free_gpr_mask = (1u << 22) | (1u << 23) | (1u << 24);
        result.free_fpr_mask = kFprScratchMask;
        emit_add_imm(b, 1, 1, 0, 0, 32, 31, 31);
        for (int i = 0; i < 3; ++i)
            emit_ldr_str_imm(b, 3, 0, 0, i, 31, 22 + i);
        for (int i = 0; i < 3; ++i) {
            b.emit((i == 0 ? 0xd53b4400 : i == 1 ? 0xd53b4420 : 0xd53b4200) | (6 + i));
            emit_ldr_str_imm(b, 3, 0, 1, i, 1, 3);
            b.emit((i == 0 ? 0xd51b4400 : i == 1 ? 0xd51b4420 : 0xd51b4200) | 3);
        }
        emit_movn(b, 1, 2, 0, 0x1234, 2);
        if (store) emit_x87_store_f32(result, b, 0, 0, 0);
        else emit_x87_arithmetic(result, b, 0, 2, X87Arithmetic::Add, 0, 0, 1);
        for (int i = 0; i < 3; ++i) {
            b.emit((i == 0 ? 0xd53b4400 : i == 1 ? 0xd53b4420 : 0xd53b4200) | 3);
            emit_ldr_str_imm(b, 3, 0, 0, i, 1, 3);
            b.emit((i == 0 ? 0xd51b4400 : i == 1 ? 0xd51b4420 : 0xd51b4200) | (6 + i));
        }
        b.emit(0x9e660003); // FMOV X3, D0
        emit_ldr_str_imm(b, 3, 0, 0, 3, 1, 3);
        emit_ldr_str_imm(b, 3, 0, 0, 4, 1, 2);
        for (int i = 0; i < 3; ++i)
            emit_ldr_str_imm(b, 3, 0, 1, i, 31, 22 + i);
        emit_add_imm(b, 1, 0, 0, 0, 32, 31, 31);
        b.emit(0xd65f03c0);
        sys_icache_invalidate(memory, b.end);
        pthread_jit_write_protect_np(1);
        auto call = reinterpret_cast<void(*)(uint16_t*, uint64_t*, double, double)>(memory);
        for (unsigned host = 0; host < 4; ++host)
            for (unsigned rc = 0; rc < 4; ++rc)
                for (unsigned neg = 0; neg < 2; ++neg) {
                    uint16_t cw = (store ? 0x007f : 0x027f) | (rc << 10);
                    uint64_t fpcr = (uint64_t(host) << 22) | (1u << 24) | (1u << 25);
                    uint64_t state[] = {fpcr, 1, 0xa0000000, 0, 0};
                    uint64_t sign = uint64_t(neg) << 63;
                    double lhs = std::bit_cast<double>((store ? 0x3ff0000010000000ULL : 0x3ff0000000000000ULL) | sign);
                    double rhs = std::bit_cast<double>(0x3ca0000000000000ULL | sign);
                    call(&cw, state, lhs, rhs);
                    uint64_t want = store ? ((uint64_t(neg) << 31) | (0x3f800000 + (rc == (neg ? 1u : 2u)))) :
                                           ((0x3ff0000000000000ULL | sign) + (rc == (neg ? 1u : 2u)));
                    assert(state[0] == fpcr && state[1] == 0x11 && state[2] == 0xa0000000);
                    assert(state[3] == want && state[4] == 0x1234);
                    ++cases;
                }
    }
    munmap(memory, 16384);
    std::printf("%d native ARM numeric/FPCR/FPSR/NZCV/borrowed-register cases passed\n", cases);
}

void single_stores() {
    for (bool pop : {false, true}) {
        ThreadContextOffsets offsets{};
        std::vector<uint32_t> code(16384);
        TranslationResult result{};
        result.insn_buf.data = code.data();
        result.insn_buf.end_cap = code.size() * sizeof(uint32_t);
        result.free_gpr_mask = kGprScratchMask;
        result.free_fpr_mask = kFprScratchMask;
        result.thread_context_offsets = &offsets;
        IRInstr instr{};
        instr.operands[0].mem.kind = IROperandKind::MemRef;
        instr.operands[0].mem.size = IROperandSize::S32;
        instr.operands[0].mem.addr_size = IROperandSize::S64;
        instr.operands[0].mem.mem_flags = 1;
        instr.set_opcode(pop ? kOpcodeName_fstp : kOpcodeName_fst);
        assert(TranslatorX87::try_translate_single_fast(&result, &instr));
        assert(result.free_gpr_mask == kGprScratchMask);
        assert(result.free_fpr_mask == kFprScratchMask);
    }
    std::puts("2 isolated FST/FSTP allocator cases passed");
}

// The same emitters built a second time and run with X87_PC24_ERROR_TERM=0.
void off_emit_x87_arithmetic(TranslationResult&, AssemblerBuffer&, int, int, X87Arithmetic, int,
                             int, int, unsigned);
void off_emit_x87_store_f32(TranslationResult&, AssemblerBuffer&, int, int, int);

// Differential check of patch 0007: PC24 arithmetic and f32 stores with the
// error-term path on and off must agree in the result, FPCR, FPSR, NZCV, the
// borrowed register and the input registers.
namespace diff {
constexpr int kStore = 5, kOps = 6, kForms = 4;
constexpr uint64_t kSign = 1ULL << 63, kInf = 0x7ffULL << 52;
struct State {
    uint64_t fpcr, fpsr, nzcv, result, borrowed, in0, in1;
    bool operator==(const State&) const = default;
};
using Call = void (*)(const uint16_t*, State*, double, double);
Call calls[2][kOps][kForms];
// FIZ, AH and NEP exist only with FEAT_AFP; without it they do not read back reliably.
uint64_t fpcr_bits = ~7ULL;

struct Random {
    uint64_t s;
    uint64_t next() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        return s;
    }
    uint64_t below(uint64_t n) { return (next() >> 11) % n; }
};

// form: destination is lhs, rhs or a third register, or all operands are one.
void build() {
    constexpr size_t kBytes = 1 << 18;
    void* memory = mmap(nullptr, kBytes, PROT_READ | PROT_WRITE | PROT_EXEC,
                        MAP_PRIVATE | MAP_ANON | MAP_JIT, -1, 0);
    assert(memory != MAP_FAILED);
    pthread_jit_write_protect_np(0);
    AssemblerBuffer b{};
    b.data = static_cast<uint32_t*>(memory);
    b.end_cap = kBytes;
    uint64_t size[2] = {};
    // Each copy of the emitters reads the switch once, on its first use.
    for (int on = 0; on < 2; ++on)
        for (int op = 0; op < kOps; ++op) {
            on ? unsetenv("X87_PC24_ERROR_TERM") : setenv("X87_PC24_ERROR_TERM", "0", 1);
            for (int form = 0; form < kForms; ++form) {
                const uint64_t start = b.end;
                TranslationResult result{};
                result.free_gpr_mask = (1u << 22) | (1u << 23) | (1u << 24);
                result.free_fpr_mask = kFprScratchMask & ~7u;
                emit_add_imm(b, 1, 1, 0, 0, 32, 31, 31);
                for (int i = 0; i < 3; ++i)
                    emit_ldr_str_imm(b, 3, 0, 0, i, 31, 22 + i);
                const uint32_t mrs[] = {0xd53b4400, 0xd53b4420, 0xd53b4200};
                for (int i = 0; i < 3; ++i) {
                    b.emit(mrs[i] | (6 + i));
                    emit_ldr_str_imm(b, 3, 0, 1, i, 1, 3);
                    b.emit((mrs[i] ^ 0x00200000) | 3);  // MSR
                }
                emit_ldr_str_imm(b, 3, 0, 1, 4, 1, 2);
                const int dst = form == 1 ? 1 : form == 2 ? 2 : 0;
                const int rhs = op == 4 ? -1 : form == 3 ? 0 : 1;
                if (op == kStore)
                    (on ? emit_x87_store_f32 : off_emit_x87_store_f32)(result, b, 0, dst, 0);
                else
                    (on ? emit_x87_arithmetic : off_emit_x87_arithmetic)(
                        result, b, 0, 2, static_cast<X87Arithmetic>(op), dst, 0, rhs, 0);
                for (int i = 0; i < 3; ++i) {
                    b.emit(mrs[i] | 3);
                    emit_ldr_str_imm(b, 3, 0, 0, i, 1, 3);
                    b.emit((mrs[i] ^ 0x00200000) | (6 + i));
                }
                const int stored[] = {dst, 0, 1};
                for (int i = 0; i < 3; ++i) {
                    b.emit(0x9e660003 | (stored[i] << 5));  // FMOV X3, D
                    emit_ldr_str_imm(b, 3, 0, 0, i ? 4 + i : 3, 1, 3);
                }
                emit_ldr_str_imm(b, 3, 0, 0, 4, 1, 2);
                for (int i = 0; i < 3; ++i)
                    emit_ldr_str_imm(b, 3, 0, 1, i, 31, 22 + i);
                emit_add_imm(b, 1, 0, 0, 0, 32, 31, 31);
                b.emit(0xd65f03c0);
                size[on] += b.end - start;
                calls[on][op][form] =
                    reinterpret_cast<Call>(static_cast<char*>(memory) + start);
            }
        }
    assert(b.data == memory && size[1] > size[0]);  // the switch changes the code
    sys_icache_invalidate(memory, b.end);
    pthread_jit_write_protect_np(1);
}

using U128 = unsigned __int128;
int width(U128 v) {
    const uint64_t high = uint64_t(v >> 64);
    return high ? 128 - std::countl_zero(high) : 64 - std::countl_zero(uint64_t(v));
}

// The PC24 result by integer arithmetic, for finite operands and a result in the
// normal double range. False when there is no such result.
bool exact(int op, uint64_t a, uint64_t b, unsigned rc, uint64_t& want) {
    const auto split = [](uint64_t v, uint64_t& m, int& e) {
        const int field = int(v >> 52) & 0x7ff;
        m = (v & 0xfffffffffffffULL) | (uint64_t(field != 0) << 52);
        e = std::max(field, 1) - 1075;
        return field != 0x7ff && m != 0;
    };
    uint64_t ma, mb = 0;
    int ea, eb = 0;
    if (!split(a, ma, ea) || (op != 4 && !split(b, mb, eb)))
        return false;
    bool negative = ((a ^ b) & kSign) != 0;
    U128 m;  // the exact result is m * 2^e, with m's last bit set if bits were lost
    int e;
    if (op == 0) {
        m = U128(ma) * mb;
        e = ea + eb;
    } else if (op == 1) {
        const int na = std::countl_zero(ma), nb = std::countl_zero(mb);
        const U128 n = U128(ma << na) << 62;
        const uint64_t d = mb << nb;
        m = n / d;
        m |= n % d != 0;
        e = ea - na - 62 - (eb - nb);
    } else if (op == 4) {
        if (a & kSign)
            return false;
        negative = false;
        const int n = std::countl_zero(ma) - 1;  // 63 significant bits, then make e even
        ea -= n;
        U128 v = U128(ma << n) << 62;
        ea -= 62;
        if (ea & 1) {
            v <<= 1;
            --ea;
        }
        uint64_t root = 0;
        for (uint64_t bit = 1ULL << 63; bit; bit >>= 1)
            if (U128(root | bit) * (root | bit) <= v)
                root |= bit;
        m = U128(root) | (U128(root) * root != v);
        e = ea / 2;
    } else {
        bool sa = a & kSign, sb = ((b & kSign) != 0) != (op == 3);
        if (ea < eb) {
            std::swap(ma, mb);
            std::swap(ea, eb);
            std::swap(sa, sb);
        }
        const int shift = ea - eb;
        const U128 big = U128(ma) << 70, small = U128(mb) << 70;
        U128 low = shift < 128 ? small >> shift : 0;
        low |= shift >= 128 || (low << shift) != small;
        e = ea - 70;
        negative = sa;
        if (sa == sb)
            m = big + low;
        else if (big >= low)
            m = big - low;
        else {
            m = low - big;
            negative = sb;
        }
        if (m == 0)
            return false;
    }
    const int drop = width(m) - 24, exponent = e + width(m) - 1;
    if (exponent < -1022 || exponent > 1022 || drop < 0)
        return false;
    uint64_t kept = uint64_t(m >> drop);
    const U128 rest = m - (U128(kept) << drop), half = drop ? U128(1) << (drop - 1) : 1;
    if (rc == 0 ? rest > half || (rest == half && (kept & 1))
                : rest != 0 && ((rc == 1 && negative) || (rc == 2 && !negative)))
        ++kept;
    // kept may be 2^24: the addition then carries into the exponent.
    want = (negative ? kSign : 0) + (uint64_t(exponent + 1022) << 52) + (kept << 29);
    return true;
}

// One operation both ways. The integer oracle is slow, so random cases sample it.
void compare(int op, int form, uint64_t a, uint64_t b, unsigned rc, uint64_t fpcr, uint64_t fpsr,
             bool oracle, uint64_t* checked) {
    const uint16_t cw = 0x007f | (rc << 10);
    fpcr &= fpcr_bits;
    State got[2];
    for (int on = 0; on < 2; ++on) {
        got[on] = {fpcr, fpsr, 0xa0000000, 0, 0x123456789abcdefULL, 0, 0};
        calls[on][op][form](&cw, &got[on], std::bit_cast<double>(a), std::bit_cast<double>(b));
    }
    uint64_t want = got[1].result;
    const uint64_t second = form == 3 ? a : b;
    if (oracle && op != kStore && exact(op, a, second, rc, want)) {
        ++*checked;
        // Known limit of the native f32 path of patch 0001, the same both ways: a
        // result one 24-bit unit below 2^-126 rounds up to 2^-126 there, because
        // f32 has only 23 bits below it and the path accepts any normal result.
        if (rc == 0 && (want & ~kSign) == 0x380fffffe0000000ULL &&
            (got[1].result & ~kSign) == 0x3810000000000000ULL)
            want = got[1].result;
    }
    if (got[0] == got[1] && got[1].result == want && got[1].fpcr == fpcr &&
        got[1].borrowed == 0x123456789abcdefULL)
        return;
    static std::mutex lock;
    std::lock_guard guard(lock);
    std::printf("op=%d form=%d rc=%u fpcr=%llx fpsr=%llx a=%016llx b=%016llx "
                "off=%016llx/%llx on=%016llx/%llx exact=%016llx\n",
                op, form, rc, fpcr, fpsr, a, b, got[0].result, got[0].fpsr, got[1].result,
                got[1].fpsr, want);
    std::fflush(stdout);
    std::abort();
}

// Host FPCR: x86 rounding and flush settings, plus the bits Rosetta may use.
constexpr uint64_t kFz = 1u << 24, kDn = 1u << 25;
constexpr uint64_t kHosts[] = {0, 1u << 22, 2u << 22, 3u << 22, kFz, kFz | (3u << 22), kDn,
                               1 /* FIZ */, 2 /* AH */, 4 /* NEP */, 6, kFz | 7};

uint64_t directed() {
    std::vector<uint64_t> values = {0, 1, 2, 0xfffffffffffffULL, 1ULL << 51, kInf, kInf | 1,
                                    kInf | (1ULL << 51), kInf | (1ULL << 51) | 5, kInf - 1,
                                    0x3fb999999999999aULL, 0x3fd5555555555555ULL};
    // Powers of two at every limit: the double range, the window of the error-term
    // path and of its operands, the f32 range, and one unit's distance in 24 and 53 bits.
    for (int e : {-1022, -1021, -970, -512, -511, -510, -257, -256, -255, -150, -149, -148, -127,
                  -126, -125, -54, -53, -52, -25, -24, -23, -1, 0, 1, 2, 64, 126, 127, 128, 129,
                  255, 256, 511, 512, 513, 514, 1022, 1023}) {
        const uint64_t p = uint64_t(e + 1023) << 52;
        for (uint64_t m : {0ULL, 1ULL, 0x0fffffffULL, 0x10000000ULL, 0x10000001ULL, 0x20000000ULL,
                           0x30000000ULL, 0xfffffe0000000ULL, 0xffffff0000000ULL,
                           0xfffffffffffffULL})
            values.push_back(p | m);
    }
    uint64_t count = 0, checked = 0;
    for (int op = 0; op < kOps; ++op)
        for (uint64_t a : values)
            for (size_t i = 0; i < (op < 4 ? values.size() : 1); ++i)
                for (unsigned signs = 0; signs < (op < 4 ? 4u : 2u); ++signs)
                    for (unsigned rc = 0; rc < 4; ++rc) {
                        const uint64_t x = a | (signs & 1 ? kSign : 0);
                        const uint64_t y = values[i] | (signs & 2 ? kSign : 0);
                        // Unary operations are few enough for every host state.
                        const size_t hosts = op < 4 ? 1 : std::size(kHosts);
                        for (size_t h = 0; h < hosts; ++h) {
                            compare(op, 0, x, y, rc, kHosts[h], 0, true, &checked);
                            ++count;
                        }
                        const size_t h = count % std::size(kHosts);
                        compare(op, count % kForms, x, y, rc, kHosts[h], 0x9f, false, &checked);
                        ++count;
                    }
    std::printf("%llu directed error-term cases match, %llu against exact results\n", count,
                checked);
    return count;
}

uint64_t make(uint64_t mantissa, int exponent, uint64_t sign) {
    return (sign & kSign) | (uint64_t(exponent + 1023) << 52) | (mantissa & 0xfffffffffffffULL);
}

uint64_t operand(Random& r, int kind) {
    const uint64_t m = r.next(), s = r.next();
    const int e = int(r.below(41)) - 20;
    switch (kind) {
        case 0: return make(m, e, s);                                      // ordinary doubles
        case 1: return make(m & ~0x1fffffffULL, e, s);                     // f32 values
        case 2: return make((m & ~0x1fffffffULL) | 0x10000000ULL, e / 8, s);  // 24-bit ties
        case 3: return make((m & ~0x1fffffffULL) + (0x10000000ULL - 4 + r.below(9)), e / 8, s);
        case 4: return make(m & (~0ULL << r.below(53)), int(r.below(2046)) - 1022, s);
        case 5: return make(m, (s & 1 ? 512 : -512) + e / 5, s);           // window edges
        case 6: return make(m & (~0ULL << (s & 31)), (s & 32 ? 128 : -127) + e / 5, s);  // f32's
        case 7: return m >> (12 + r.below(52)) | (s & kSign);              // subnormals, zeros
        default: return m;                                                 // any encoding
    }
}

void random_cases(uint64_t count, uint64_t seed, uint64_t* checked) {
    Random r{seed};
    for (uint64_t i = 0; i < count; ++i) {
        const int op = int(r.below(kOps)), form = int(r.below(kForms));
        const int kind = int(r.below(12));
        uint64_t a = operand(r, std::min(kind, 8));
        uint64_t b = operand(r, r.below(3) ? std::min(kind, 8) : int(r.below(9)));
        if (kind >= 9 && op != 2 && op != 3) {
            // Aim the exact result at a 24-bit tie, a few units of the double away.
            const double t = std::bit_cast<double>(operand(r, 2));
            const double y = std::bit_cast<double>(operand(r, int(r.below(2))));
            const double x = op == 0 ? t / y : op == 1 ? t * y : op == 4 ? t * t : t;
            a = std::bit_cast<uint64_t>(x) + r.below(5) - 2;
            b = std::bit_cast<uint64_t>(y);
        }
        const uint64_t mix = r.next();
        const uint64_t fpcr = mix & 7 ? 0 : kHosts[(mix >> 3) % std::size(kHosts)];
        const uint64_t fpsr = (mix >> 40) & 0x9f;
        compare(op, form, a, b, (mix >> 32) & 3, fpcr, fpsr, (mix >> 50) % 8 == 0, checked);
    }
}

void run() {
    build();
    int afp = 0;
    size_t size = sizeof(afp);
    if (sysctlbyname("hw.optional.arm.FEAT_AFP", &afp, &size, nullptr, 0) == 0 && afp)
        fpcr_bits = ~0ULL;
    std::printf("host FIZ, AH and NEP %s\n", afp ? "tested" : "not tested: no FEAT_AFP");
    directed();
    const char* text = std::getenv("X87_DIFF_CASES");
    const uint64_t total = text ? std::strtoull(text, nullptr, 0) : 40'000'000;
    // The case set depends on the seeds alone, not on the machine.
    constexpr uint64_t kStreams = 4;
    uint64_t checked[kStreams * 16] = {};  // apart, so that threads do not share a cache line
    std::vector<std::thread> threads;
    for (uint64_t i = 0; i < kStreams; ++i)
        threads.emplace_back(random_cases, total / kStreams, 0x9e3779b97f4a7c15ULL * (i + 1),
                             &checked[i * 16]);
    for (auto& thread : threads)
        thread.join();
    uint64_t sum = 0;
    for (uint64_t v : checked)
        sum += v;
    std::printf("%llu random error-term cases match, %llu against exact results\n",
                total / kStreams * kStreams, sum);
}
}  // namespace diff

// A PC24 run with one arithmetic node keeps its single-precision fast body
// (0005 lowered the threshold from two), and that body reads a register still
// in its 80-bit slot straight into an f32 (FMOV S, W) instead of converting
// it to binary64 and checking the narrowing with FCMEQ.
void native_slot_fast_read() {
    using namespace X87IR;
    Context ctx{};
    ctx.init();
    int16_t x = ctx.resolve(0);
    ctx.slot_val[0] = ctx.add_node(Op::FAdd, x, x);
    ctx.native_depths = 1;
    ThreadContextOffsets offsets{};
    std::vector<uint32_t> code(16384);
    TranslationResult result{};
    result.insn_buf.data = code.data();
    result.insn_buf.end_cap = code.size() * sizeof(uint32_t);
    result.free_gpr_mask = kGprScratchMask;
    result.free_fpr_mask = kFprScratchMask;
    result.thread_context_offsets = &offsets;
    result.x87_cache.run_remaining = 1;
    lower(ctx, &result);
    assert(result.alloc_failure == nullptr);
    bool entry = false, direct = false, narrow = false;
    for (size_t i = 0; i < result.insn_buf.end / 4; ++i) {
        uint32_t w = code[i], next = code[i + 1];
        uint32_t rt = w & 31;
        // LDRH Wt, [Xn]; UBFX Wt, Wt, #8, #4: the entry check, not patched to a branch.
        if ((w & 0xfffffc00u) == 0x79400000u && next == (0x53082c00u | rt << 5 | rt))
            entry = true;
        if ((w & 0xfffffc00u) == 0x1e270000u)  // FMOV S, W
            direct = true;
        if ((w & 0xffe0fc00u) == 0x5e60e400u)  // FCMEQ D, D, D
            narrow = true;
    }
    assert(entry && direct && !narrow);
    std::puts("1 native-slot PC24 fast-body case passed");
}

int main() {
    numeric();
    single_stores();
    native_slot_fast_read();
    diff::run();
    using namespace X87IR;
    int cases = 0;
    for (Op op : {Op::FAdd, Op::FSub, Op::FMul, Op::FDiv, Op::FSqrt}) {
        for (bool same_input : {false, true}) {
            if (op == Op::FSqrt && same_input) continue;
            for (int retained = 0; retained < 4; ++retained) {
                if (op == Op::FSqrt && retained > 1) continue;
                Context ctx{};
                ctx.init();
                int16_t lhs = ctx.add_node(Op::ConstOne);
                int16_t rhs = op == Op::FSqrt ? -1 :
                              same_input ? lhs : ctx.add_node(Op::ConstOne);
                int16_t out = ctx.add_node(op, lhs, rhs);
                ctx.slot_val[0] = out;
                if (retained & 1) ctx.slot_val[1] = lhs;
                if (retained & 2) ctx.slot_val[2] = rhs;
                bool can_reuse = same_input ? retained == 0 :
                                 op == Op::FSqrt ? retained == 0 : retained != 3;
                int expected = out + !can_reuse + (op == Op::FSqrt ? 2 : 3);
                check(ctx, expected, out);
                ++cases;

                // Reuse the output repeatedly. Duplicate dying inputs must not
                // free it twice or lower the live count of subsequent nodes.
                for (int i = 0; i < 3; ++i) {
                    out = ctx.add_node(op, out, op == Op::FSqrt ? -1 : out);
                }
                ctx.slot_val[0] = out;
                check(ctx, expected, op == Op::FSqrt || same_input ? 1 : 2);
                ++cases;
            }
        }
    }
    std::printf("%d native lowerer/pressure cases passed\n", cases);
}
"""


REGION_HARNESS = r"""
#include <mach/mach.h>
#include <mach/mach_vm.h>

#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <initializer_list>

std::atomic<uint64_t> g_statVmSyscalls{0};

GUEST_MAX_PROTECTION

// The same lookup through the full submap info.
bool full(mach_port_t task, uint64_t va, vm_prot_t& prot, uint64_t& end, int& submaps) {
    natural_t depth = 0;
    submaps = 0;
    for (;;) {
        mach_vm_address_t address = va;
        mach_vm_size_t size = 0;
        vm_region_submap_info_data_64_t info{};
        mach_msg_type_number_t count = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (mach_vm_region_recurse(task, &address, &size, &depth,
                                   reinterpret_cast<vm_region_recurse_info_t>(&info),
                                   &count) != KERN_SUCCESS || va < address) {
            return false;
        }
        if (info.is_submap != 0) {
            depth++;
            submaps++;
            continue;
        }
        prot = info.max_protection;
        end = address + size;
        return true;
    }
}

int main() {
    const mach_port_t task = mach_task_self();
    // A hole between two mappings, and a page whose maximum allows writing
    // while its protection does not, as Rosetta leaves translated RWX pages.
    const uint64_t page = vm_page_size;
    mach_vm_address_t base = 0;
    assert(mach_vm_allocate(task, &base, 3 * page, VM_FLAGS_ANYWHERE) == KERN_SUCCESS);
    assert(mach_vm_deallocate(task, base + page, page) == KERN_SUCCESS);
    assert(mach_vm_protect(task, base, page, 0, VM_PROT_READ) == KERN_SUCCESS);
    vm_prot_t prot = VM_PROT_NONE;
    uint64_t end = 0;
    assert(guestMaxProtection(task, base + page - 1, prot, end));
    assert((prot & VM_PROT_WRITE) != 0 && end == base + page);
    assert(!guestMaxProtection(task, base + page, prot, end));
    assert(guestMaxProtection(task, base + 2 * page, prot, end));

    int points = 0, mapped = 0, unmapped = 0, shared = 0;
    const auto compare = [&](uint64_t va) {
        vm_prot_t want = VM_PROT_NONE, got = VM_PROT_NONE;
        uint64_t wantEnd = 0, gotEnd = 0;
        int submaps = 0;
        const bool wantFound = full(task, va, want, wantEnd, submaps);
        const bool gotFound = guestMaxProtection(task, va, got, gotEnd);
        assert(gotFound == wantFound && got == want && gotEnd == wantEnd);
        points++;
        (wantFound ? mapped : unmapped)++;
        shared += wantFound && submaps != 0;
    };
    // Every mapping, submaps such as the shared cache included, and its neighbours.
    for (mach_vm_address_t va = 0;;) {
        mach_vm_address_t address = va;
        mach_vm_size_t size = 0;
        natural_t depth = 1000;
        vm_region_submap_short_info_data_64_t info{};
        mach_msg_type_number_t count = VM_REGION_SUBMAP_SHORT_INFO_COUNT_64;
        if (mach_vm_region_recurse(task, &address, &size, &depth,
                                   reinterpret_cast<vm_region_recurse_info_t>(&info),
                                   &count) != KERN_SUCCESS) {
            break;
        }
        for (uint64_t at : {address - 1, address, address + page, address + size - 1}) {
            compare(at);
        }
        va = address + size;
    }
    compare(~uint64_t{0});
    assert(mapped > 0 && unmapped > 0 && shared > 0);
    std::printf("%d region lookups match (%d unmapped, %d in a submap)\n", points, unmapped, shared);
}
"""


class X87PatchTests(unittest.TestCase):
    def test_revision_matches_sources_json(self):
        locked = json.loads((ROOT / "config/sources.json").read_text())["x87sidecar"]["revision"]
        self.assertRegex(REVISION, r"^[0-9a-f]{40}$")
        self.assertEqual(REVISION, locked)

    def skip_or_fail(self, reason):
        # CI sets X87SIDECAR_REQUIRED so a missing prerequisite fails, not skips.
        if os.environ.get("X87SIDECAR_REQUIRED") == "1":
            self.fail(reason)
        self.skipTest(reason)

    def prepare_patched_source(self, work):
        """Archive the pinned revision into work, apply every patch, and return the compiler."""
        source = Path(
            os.environ.get("X87SIDECAR_SOURCE", ROOT / ".build/release/sources/x87sidecar")
        )
        compiler = shutil.which("clang++")
        if sys.platform != "darwin" or platform.machine() != "arm64" or compiler is None:
            self.skip_or_fail("requires native arm64 macOS and clang++")
        if not (source / ".git").exists():
            self.skip_or_fail("requires the pinned x87sidecar git checkout")
        # A source prepared before a pin bump lacks the new revision until the next build.
        pinned = subprocess.run(
            ["git", "-C", str(source), "cat-file", "-e", REVISION + "^{commit}"],
            capture_output=True,
        )
        if pinned.returncode != 0:
            self.skip_or_fail(f"{source} does not contain the pinned revision {REVISION}")

        archive = subprocess.run(
            ["git", "-C", str(source), "archive", REVISION], check=True, capture_output=True
        ).stdout
        subprocess.run(["tar", "-x", "-C", str(work)], input=archive, check=True)
        for patch in PATCHES:  # in order, as trackmania_mac.build.runtime_builder applies them
            subprocess.run(
                ["git", "apply", "--check", "--whitespace=error-all", str(patch)],
                cwd=work,
                check=True,
            )
            subprocess.run(["git", "apply", str(patch)], cwd=work, check=True)
        return compiler

    def test_region_lookup_matches_full_query(self):
        """guestMaxProtection of 0008 answers like the full region query, in this process."""
        with tempfile.TemporaryDirectory(prefix="x87-region-test-") as directory:
            work = Path(directory)
            compiler = self.prepare_patched_source(work)
            sidecar = (work / "rosetta_loader/src/sidecar.cpp").read_text()
            start = sidecar.index("bool guestMaxProtection(")
            function = sidecar[start : sidecar.index("\n}\n", start) + 3]
            self.assertIn("VM_REGION_SUBMAP_SHORT_INFO_COUNT_64", function)
            harness = work / "region_test.cpp"
            harness.write_text(REGION_HARNESS.replace("GUEST_MAX_PROTECTION", function))
            executable = work / "region_test"
            subprocess.run(
                [compiler, "-std=c++23", "-UNDEBUG", str(harness), "-o", str(executable)],
                check=True,
            )
            subprocess.run([str(executable)], cwd=work, check=True, timeout=SUBPROCESS_TIMEOUT)

    def test_native_pressure_matches_lowerer(self):
        with tempfile.TemporaryDirectory(prefix="x87-patch-test-") as directory:
            work = Path(directory)
            compiler = self.prepare_patched_source(work)
            harness = work / "pressure_test.cpp"
            harness.write_text(HARNESS)
            include = work / "rosetta_core/include"
            sources = work / "rosetta_core/src"
            flags = [compiler, "-std=c++23", "-O0", "-g", "-UNDEBUG", "-I", str(include)]
            objects = []
            # Only the lowerer and its emitter dependencies. No loader, hooks,
            # Wine, CMake configuration, or prepared build artifacts are used.
            for name in (
                "X87IRLower",
                "X87Precision",
                "AssemblerHelpers",
                "AssemblerBuffer",
                "TranslatorHelpers",
                "TranslatorX87Helpers",
                "TranslatorX87Transcendental",
                "TranscendentalHelper",
                "TranslatorX87",
                "TranslatorX87Single",
                "X87Cache",
                "CoreConfig",
                "IRInstr",
                "OpcodeCompatibility",
                "TranslatorX87F80",
            ):
                obj = work / f"{name}.o"
                extra = (
                    ["-Dalloc_free_fpr=x87_test_alloc_free_fpr"]
                    if name == "TranslatorHelpers"
                    else []
                )
                subprocess.run(
                    [*flags, *extra, "-c", str(sources / f"{name}.cpp"), "-o", str(obj)], check=True
                )
                objects.append(str(obj))
            # A second copy of the emitters, so one process can compare the
            # X87_PC24_ERROR_TERM=0 code with the default.
            off = work / "X87PrecisionOff.o"
            subprocess.run(
                [
                    *flags,
                    "-Demit_x87_arithmetic=off_emit_x87_arithmetic",
                    "-Demit_x87_store_f32=off_emit_x87_store_f32",
                    "-c",
                    str(sources / "X87Precision.cpp"),
                    "-o",
                    str(off),
                ],
                check=True,
            )
            objects.append(str(off))
            executable = work / "pressure_test"
            subprocess.run(
                [*flags, "-O2", str(harness), *objects, "-Wl,-dead_strip", "-o", str(executable)],
                check=True,
            )
            subprocess.run([str(executable)], cwd=work, check=True)
            if os.environ.get("X87SIDECAR_BUILD_PROOF") == "1":
                build = work / "build"
                subprocess.run(
                    ["cmake", "-S", str(work), "-B", str(build), "-DCMAKE_OSX_ARCHITECTURES=arm64"],
                    check=True,
                )
                subprocess.run(["cmake", "--build", str(build), "-j", "8"], check=True)
                env = dict(
                    os.environ,
                    TRACKMANIA_MAC_X87_SRC=str(build),
                    TRACKMANIA_MAC_X87_SOURCE_ONLY="1",
                )
                subprocess.run(
                    ["bash", str(ROOT / "src/shell/tools/probes/smoke-x87sidecar.sh")],
                    env=env,
                    check=True,
                    timeout=300,
                )
                self.compare_error_term_in_guest(work, build / "bin/x87sidecar")
                self.signals_in_error_term(work, build / "bin/x87sidecar")

    MODES = (
        {},
        {"X87_PC24_RUNS": "0"},
        {"X87_DISABLE_X87_IR": "1"},
        {"X87_DISABLE_X87_IR": "1", "X87_DISABLE_ALL_FUSIONS": "1"},
        {"X87_FPR_POOL_LIMIT": "5"},
    )

    def guest_program(self, work, name):
        program = work / name
        subprocess.run(
            ["clang", "-arch", "x86_64", "-O2", "-Wall", "-Wextra", "-Werror"]
            # The handshake lets --cooperative hook the program, as Wine does for games.
            + ["-I", str(work / "rosetta_loader/src"), str(work / "tests/coop_handshake.c")]
            + [str(ROOT / f"tests/{name}.c"), "-o", str(program)],
            check=True,
        )
        clean = {k: v for k, v in os.environ.items() if not k.startswith("X87_")}
        clean.update(X87_ENABLE_FMA_CONTRACT="0", X87_FAST_ROUND="0")
        return program, clean

    def signals_in_error_term(self, work, sidecar):
        """A signal inside the error-term path neither aborts the program nor changes a result."""
        program, clean = self.guest_program(work, "x87-signal-storm")
        for mode in self.MODES:
            with self.subTest(mode=mode):
                subprocess.run(
                    [str(sidecar), "--cooperative", str(program)],
                    env={**clean, **mode},
                    check=True,
                    timeout=SUBPROCESS_TIMEOUT,
                )

    def compare_error_term_in_guest(self, work, sidecar):
        """The random cases of x87-precision.c print the same with the switch on and off."""
        program, clean = self.guest_program(work, "x87-precision")
        for mode in self.MODES:
            with self.subTest(mode=mode):
                # The translator logs to the same output, also in the middle of a line.
                outputs = [
                    re.sub(rb"\[rosettax87\][^\n]*\n", b"", output)
                    for output in self.precision_outputs(sidecar, program, {**clean, **mode})
                ]
                self.assertIn(b"PC24 random chain RC=3 hash=", outputs[0])
                # Under stock Rosetta, so without the hook, x87 code sets no MXCSR flag.
                self.assertNotIn(b" flags=00", outputs[0])
                self.assertEqual(*outputs)

    def precision_outputs(self, sidecar, program, env):
        return [
            subprocess.run(
                [str(sidecar), "--cooperative", str(program)],
                env={**env, "X87_PC24_ERROR_TERM": switch},
                check=True,
                stdout=subprocess.PIPE,
                timeout=SUBPROCESS_TIMEOUT,
            ).stdout
            for switch in ("0", "1")
        ]


if __name__ == "__main__":
    unittest.main()
