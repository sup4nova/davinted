import { describe, expect, it } from "vitest";
import { estimateError, margin, numbers, proxyAllowed, safeJoin } from "../src/lib.js";

describe("margin", () => {
  it("subtracts cost from sale", () => expect(margin("20.00", "7.5")).toBe(12.5));
  it("is null when a number is missing", () => {
    expect(margin(null, "5")).toBeNull();
    expect(margin("5", "")).toBeNull();
  });
});

describe("estimateError", () => {
  it("is real minus estimated", () => expect(estimateError(10, 7.5)).toBe(-2.5));
  it("is null without both", () => expect(estimateError(null, 3)).toBeNull());
});

describe("safeJoin", () => {
  it("accepts a path inside the root", () => expect(safeJoin("/data", "/data/a/b.jpg")).toBe("/data/a/b.jpg"));
  it("rejects traversal and siblings", () => {
    expect(safeJoin("/data", "/data/../etc/passwd")).toBeNull();
    expect(safeJoin("/data", "/database/x.jpg")).toBeNull();
    expect(safeJoin("/data", null)).toBeNull();
  });
});

describe("proxyAllowed", () => {
  it("allows listed routes", () => {
    expect(proxyAllowed("POST", "items/12/approve")).toBe(true);
    expect(proxyAllowed("POST", "booster/actions/3/approve")).toBe(true);
  });
  it("blocks unknown routes, wrong methods and traversal", () => {
    expect(proxyAllowed("DELETE", "items/12")).toBe(false);
    expect(proxyAllowed("POST", "items/12/approve/../x")).toBe(false);
    expect(proxyAllowed("GET", "session")).toBe(false);
  });
});

describe("numbers", () => {
  it("converts listed keys", () => expect(numbers([{ a: "1.5", b: "x" }], ["a"])).toEqual([{ a: 1.5, b: "x" }]));
});
