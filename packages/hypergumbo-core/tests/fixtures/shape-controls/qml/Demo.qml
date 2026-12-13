// SPDX-License-Identifier: AGPL-3.0-or-later
import QtQuick 2.0

Item {
    function alpha(x) {
        if (x > 10) {
            return 1;
        } else {
            return 2;
        }
    }

    function beta(y) {
        if (y > 20) {
            return 3;
        } else {
            return 4;
        }
    }

    function gamma(z) {
        while (z > 0) {
            z -= 1;
        }
        return z;
    }
}
