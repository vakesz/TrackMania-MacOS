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
#include <vector>
#include <pthread.h>
#include <sys/mman.h>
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
            executable = work / "pressure_test"
            subprocess.run(
                [*flags, str(harness), *objects, "-Wl,-dead_strip", "-o", str(executable)],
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


if __name__ == "__main__":
    unittest.main()
