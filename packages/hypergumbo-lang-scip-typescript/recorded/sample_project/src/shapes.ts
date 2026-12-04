export interface Shape {
  name: string;
  area(): number;
}

export type Sides = 3 | 4;

export enum Colour {
  Red,
  Blue,
}

export class Square implements Shape {
  name = "square";
  private side: number;

  constructor(side: number) {
    this.side = side;
  }

  get size(): number {
    return this.side;
  }

  set size(value: number) {
    this.side = value;
  }

  area(): number {
    return scale(this.side, this.side);
  }

  describe = () => label(this);
}

export function scale(value: number): number;
export function scale(value: number, by: number): number;
export function scale(value: number, by?: number): number {
  return value * (by ?? 1);
}

export const label =
  (shape: Shape): string => {
    return shape.name + ":" + shape.area();
  };
