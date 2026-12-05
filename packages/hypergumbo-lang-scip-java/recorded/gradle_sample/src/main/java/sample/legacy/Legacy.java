// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.legacy;

import sample.Circle;

public class Legacy {
    private final double size;

    public Legacy(double size) {
        this.size = size;
    }

    public double weight() {
        return new Circle(size).area();
    }
}
