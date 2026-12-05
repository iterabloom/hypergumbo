// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.app;

import sample.shapes.Circle;
import sample.shapes.Shape;
import sample.shapes.Square;

public class App {
    public static double run() {
        Circle circle = new Circle(2.0);
        Circle bigger = circle.scale(3);
        Circle smaller = circle.scale(0.5);
        Shape square = Square.unit();
        Registry registry = new Registry().add(bigger).add(smaller).add(square);
        System.out.println(square.describe());
        return registry.total();
    }

    public static void main(String[] args) {
        System.out.println(run());
    }
}
