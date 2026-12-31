// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

#include <stdint.h>

struct IcelandGpuCadence {
    uint64_t last = 0;
    uint64_t period = 0;
    unsigned slowFrames = 0;

    bool noteFrame(uint64_t now, uint64_t refreshPeriod) {
        if (!refreshPeriod || refreshPeriod != period || now <= last || now - last > 6 * refreshPeriod) {
            slowFrames = 0;
        } else if (now - last >= refreshPeriod + refreshPeriod / 2) {
            if (slowFrames < 16) ++slowFrames;
        } else {
            slowFrames = slowFrames > 2 ? slowFrames - 2 : 0;
        }
        last = now;
        period = refreshPeriod;
        return slowFrames >= 8;
    }

    static bool quiet(uint64_t now, uint64_t presented, uint64_t timeout, bool slowCadence,
                      bool input, bool pending, unsigned busy, unsigned mode) {
        if (!presented || now < presented || input || pending || busy >= 25 || mode >= 2) return false;
        return slowCadence || now - presented >= timeout;
    }
};
