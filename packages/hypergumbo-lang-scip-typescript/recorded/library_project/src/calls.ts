import * as fs from "fs";
import { readFile } from "node:fs/promises";
import { Socket } from "net";
import { useRef } from "react";
import { render } from "@testing-library/react";

export async function platform(xs: number[], m: Map<string, number>, ws: WebSocket) {
  fetch("u");
  setTimeout(() => {}, 1);
  console.log("x");
  JSON.stringify(xs);
  Object.assign({}, {});
  Promise.all([]);
  localStorage.setItem("k", "v");
  localStorage?.removeItem("k");
  window!.alert("a");
  window.fetch("u");
  xs.push(1);
  m.get("k");
  ws.send("d");
  "abc".toUpperCase();
  Array.isArray(xs);
  console
    .warn("x");
}

export async function node(s: Socket) {
  fs.readFileSync("p");
  await readFile("p");
  s.write("d");
  process.exit(0);
  new Socket();
}

export function dependency() {
  useRef(null);
  render(null as never);
}

export function mentioned(when: Date) {
  return when.getTime;
}

export function notEdges() {
  String(1);
  new Map<string, number>();
}

console.log("top");
