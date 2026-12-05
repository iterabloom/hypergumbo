import { double, FooService, helper, Left, Right, Store, Track } from "./service";

@Track()
export class Bar {
  constructor(private foo: FooService) {}

  run(): number {
    return this.foo.foo();
  }

  handle = (value: number): number => helper(value);

  chain(store: Store): string {
    return [1, 2]
      .map((n) => double(n))
      .filter((n) => n > 0)
      .join(store.load("sep"));
  }

  fetch(store: Store): string {
    return store
      .load("key");
  }

  either(side: Left | Right, callback: () => number): number {
    return side.run() + callback();
  }
}

const handlers = {
  twice(value: number): number {
    return double(helper(value));
  },
};

export function main(store: Store): string {
  [1].forEach((n) => helper(n));
  const text = "é😀" + store.load("k");
  return text + handlers.twice(1);
}
