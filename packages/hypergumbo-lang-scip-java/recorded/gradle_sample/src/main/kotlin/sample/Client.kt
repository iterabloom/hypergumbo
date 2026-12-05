// SPDX-License-Identifier: AGPL-3.0-or-later
package sample

class Call(private val shape: Shape) {
    fun execute(): Double = shape.area()
}

class Client {
    fun newCall(shape: Shape): Call = Call(shape)
}

fun run(): Double {
    val client = Client()
    val call = client.newCall(Circle(2.0))
    val first = call.execute()
    val bigger = Circle.unit().scale(3)
    val smaller = bigger.scale(0.5)
    val legacy = sample.legacy.Legacy(4.0)
    return first + totalArea(listOf(bigger, smaller, Square(1.0))) + legacy.weight()
}
