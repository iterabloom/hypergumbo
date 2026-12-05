// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.app;

import java.util.ArrayList;
import java.util.List;
import sample.shapes.Shape;

public class Registry {
    private final List<Shape> shapes = new ArrayList<>();

    public Registry add(Shape shape) {
        shapes.add(shape);
        return this;
    }

    public double total() {
        double sum = 0;
        for (Shape shape : shapes) {
            sum += shape.area();
        }
        return sum;
    }
}
