import { Square } from "../src/shapes";

export function report(): string {
  return new Square(1).describe();
}
