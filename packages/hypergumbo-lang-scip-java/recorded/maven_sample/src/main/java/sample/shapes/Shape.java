// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.shapes;

public interface Shape {
    double area();

    default String describe() {
        return "shape of area " + area();
    }
}
