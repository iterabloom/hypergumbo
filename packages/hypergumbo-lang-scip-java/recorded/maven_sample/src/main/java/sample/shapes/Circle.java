// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.shapes;

public class Circle implements Shape {
    private double radius;

    public Circle(double radius) {
        this.radius = radius;
    }

    public Circle() {
        this(1.0);
    }

    @Override
    public double area() {
        return Math.PI * radius * radius;
    }

    public Circle scale(int factor) {
        return new Circle(radius * factor);
    }

    public Circle scale(double factor) {
        return new Circle(radius * factor);
    }
}
