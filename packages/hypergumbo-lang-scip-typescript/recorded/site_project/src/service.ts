export function helper(value: number): number {
  return value + 1;
}

export const double = (value: number): number => helper(value) * 2;

export function Track(): (target: object) => void {
  return () => undefined;
}

export class Store {
  load(key: string): string {
    return key;
  }
}

export class FooService {
  foo(): number {
    return 1;
  }
}

export interface Left {
  run(): number;
}

export interface Right {
  run(): number;
}
