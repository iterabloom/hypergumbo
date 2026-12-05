// SPDX-License-Identifier: AGPL-3.0-or-later
package sample.app;

import sample.shapes.Circle;

public class AppCheck {
    public static boolean check() {
        return App.run() > new Circle().area();
    }
}
