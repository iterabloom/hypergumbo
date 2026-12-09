export interface IService {
  run(): number;
}

export interface IBase {
  ping(): void;
}

export interface IDerived extends IBase {
  pong(): void;
}

export class Base {
  run(): number {
    return 1;
  }
}

export class Single implements IService {
  run(): number {
    return 2;
  }
}

export class MyService
  extends Base
  implements IService, IDerived {
  inner: IService | null = null;

  run(): number {
    const self: IService = this;
    super.run();
    return this.inner ? this.inner.run() : self.run();
  }

  ping(): void {}
  pong(): void {}
}

export class Tiny implements IBase { other: IBase | null = null; ping(): void {} }
