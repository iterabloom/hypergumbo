import { Colour, label, scale, Shape, Square } from "./shapes";

class Registry {
  constructor(private shapes: Shape[]) {}

  total(): number {
    let sum = 0;
    this.shapes.forEach((shape) => {
      sum += shape.area();
    });
    return sum;
  }

  names(): string[] {
    return this.shapes
      .map((shape) => label(shape))
      .filter((text) => text.length > 0);
  }
}

const handlers = {
  double(value: number): number {
    return scale(value, 2);
  },
};

export function main(): number {
  const registry = new Registry([new Square(2)]);
  registry.names();
  return registry.total() + handlers.double(Colour.Red);
}

main();
