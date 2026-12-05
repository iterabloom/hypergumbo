// SPDX-License-Identifier: AGPL-3.0-or-later
package sample

object RunCheck {
    fun check(): Boolean = run() > Circle().area()
}
