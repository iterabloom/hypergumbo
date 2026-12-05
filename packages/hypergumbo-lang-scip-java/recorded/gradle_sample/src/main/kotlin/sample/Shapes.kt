// SPDX-License-Identifier: AGPL-3.0-or-later
package sample

interface Shape {
    fun area(): Double
}

class Circle(private val radius: Double) : Shape {
    constructor() : this(1.0)

    override fun area(): Double = Math.PI * radius * radius

    fun scale(factor: Int): Circle = Circle(radius * factor)

    fun scale(factor: Double): Circle = Circle(radius * factor)

    companion object {
        fun unit(): Circle = Circle()
    }
}

data class Square(val side: Double) : Shape {
    override fun area(): Double = side * side
}

fun totalArea(shapes: List<Shape>): Double = shapes.sumOf { it.area() }
