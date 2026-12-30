// Enumerate labeled relations and verify implication witnesses up to five vertices.
#include <algorithm>
#include <array>
#include <cstdint>
#include <iostream>
#include <set>

enum Property { REF, SYM, TRA, IRF, ANS, ASM, ACC, NTR, ANT };

unsigned profile(unsigned mask, unsigned n) {
    std::array<unsigned, 5> rows{}, reach{};
    const unsigned row_mask = (1U << n) - 1U;
    unsigned active = 0, loops = 0;
    for (unsigned i = 0; i < n; ++i) {
        rows[i] = (mask >> (n * i)) & row_mask;
        active |= rows[i] | (rows[i] ? 1U << i : 0);
        loops |= rows[i] & (1U << i);
    }

    bool sym = true, ans = true, tra = true, ant = true;
    for (unsigned i = 0; i < n; ++i) {
        unsigned reverse = 0, composed = 0;
        for (unsigned j = 0; j < n; ++j) {
            if ((rows[j] >> i) & 1U) reverse |= 1U << j;
            if ((rows[i] >> j) & 1U) composed |= rows[j];
        }
        sym &= rows[i] == reverse;
        ans &= (rows[i] & reverse & ~(1U << i)) == 0;
        tra &= (composed & ~rows[i]) == 0;
        ant &= (composed & rows[i]) == 0;
    }

    bool acc = false;
    if (loops == 0 && ans) {
        reach = rows;
        for (unsigned k = 0; k < n; ++k) {
            for (unsigned i = 0; i < n; ++i) {
                if ((reach[i] >> k) & 1U) reach[i] |= reach[k];
            }
        }
        acc = true;
        for (unsigned i = 0; i < n; ++i) acc &= ((reach[i] >> i) & 1U) == 0;
    }
    return ((active == loops) << REF) | (sym << SYM) | (tra << TRA) |
           ((loops == 0) << IRF) | (ans << ANS) | ((ans && loops == 0) << ASM) |
           (acc << ACC) | ((!tra) << NTR) | (ant << ANT);
}

int main() {
    std::array<int, 512> min_size;
    min_size.fill(-1);
    std::array<unsigned, 512> witness{};
    std::array<unsigned, 6> cases{};
    for (unsigned n = 0; n <= 5; ++n) {
        cases[n] = 1U << (n * n);
        for (unsigned mask = 0; mask < cases[n]; ++mask) {
            const auto code = profile(mask, n);
            if (min_size[code] < 0) {
                min_size[code] = n;
                witness[code] = mask;
            }
        }
    }
    unsigned implications = 0, max_smallest = 0;
    std::array<unsigned, 6> counterexamples{};
    for (unsigned a = 0; a < min_size.size(); ++a) {
        for (unsigned b = 0; b < min_size.size(); ++b) {
            int first = 6;
            for (unsigned p = 0; p < min_size.size(); ++p) {
                if (min_size[p] >= 0 && (p & a) == a && (p & b) != b) {
                    first = std::min(first, min_size[p]);
                }
            }
            if (first == 6) ++implications;
            else {
                ++counterexamples[first];
                max_smallest = std::max(max_smallest, static_cast<unsigned>(first));
            }
        }
    }
    std::cout << "{\"relations_by_size\":[";
    for (unsigned n = 0; n <= 5; ++n) std::cout << (n ? "," : "") << cases[n];
    std::cout << "],\"profiles\":[";
    bool comma = false;
    for (unsigned i = 0; i < min_size.size(); ++i) {
        if (min_size[i] < 0) continue;
        if (comma) std::cout << ",";
        comma = true;
        std::cout << "{\"code\":" << i << ",\"min_size\":" << min_size[i]
                  << ",\"witness_mask\":" << witness[i] << "}";
    }
    std::cout << "],\"implications\":" << implications << ",\"smallest_counterexamples_by_size\":[";
    for (unsigned n = 0; n <= 5; ++n) std::cout << (n ? "," : "") << counterexamples[n];
    std::cout << "],\"max_smallest_counterexample\":" << max_smallest << "}\n";
}
