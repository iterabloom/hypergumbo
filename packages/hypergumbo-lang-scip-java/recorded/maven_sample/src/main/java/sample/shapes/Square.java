// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.shapes;

public class Square implements Shape {
    private final double side;

    public Square(double side) {
        this.side = side;
    }

    @Override
    public double area() {
        return side * side;
    }

    public static Square unit() {
        return new Square(1.0);
    }
}
