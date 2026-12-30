import assert from "node:assert/strict";
import { test } from "node:test";

import { mutate, query } from "@/lib/request";

import cashSessionApi from "@/types/cashSessionApi";

let token: string | null = null;
Object.defineProperty(globalThis, "window", {
  value: {
    CARE_API_URL: "https://care.example.org",
    __CORE_ENV__: { decimal: { accountingPrecision: 3 } },
  },
});
Object.defineProperty(globalThis, "localStorage", {
  value: {
    getItem: (key: string) => (key === "care_access_token" ? token : null),
  },
});

const pathParams = { facilityId: "clinic" };
const loadCounters = query(cashSessionApi.listCounters, { pathParams });

test("cash requests require a signed-in CARE user", async (context) => {
  token = null;
  const request = context.mock.method(globalThis, "fetch", () => {
    throw new Error("Unexpected network request");
  });
  await assert.rejects(
    loadCounters({ signal: new AbortController().signal }),
    /No authenticated CARE session/,
  );
  assert.equal(request.mock.callCount(), 0);
});

test("session actions use the current token and CARE facility", async (context) => {
  token = "care-session";
  const body = { counter_x_care_id: "counter" };
  context.mock.method(globalThis, "fetch", (url: URL, options: RequestInit) => {
    assert.equal(
      url.href,
      "https://care.example.org/api/care_odoo_community/facility/clinic/cash-session/close/",
    );
    assert.equal(options.method, "PUT");
    assert.equal(
      new Headers(options.headers).get("Authorization"),
      "Bearer care-session",
    );
    assert.deepEqual(JSON.parse(String(options.body)), body);
    return Response.json({ success: true, session: null });
  });
  const result = await mutate(cashSessionApi.closeSession, { pathParams })(
    body,
  );
  assert.equal(result.success, true);
});

test("cash failures preserve the status and hide upstream details", async (context) => {
  token = "care-session";
  context.mock.method(globalThis, "fetch", () =>
    Response.json({ detail: "Odoo server error" }, { status: 403 }),
  );
  await assert.rejects(loadCounters({ signal: new AbortController().signal }), {
    message: "CARE cash request failed",
    status: 403,
  });
});

test("coin totals preserve CARE accounting precision", async () => {
  const { add, multiply, round, zodDecimal } = await import("@/lib/decimal");
  assert.equal(round(add(multiply("0.025", 3), "0.100")), "0.175");
  const amount = zodDecimal({ min: 0 });
  assert.equal(amount.parse("5"), "5.000");
  assert.equal(amount.safeParse("Infinity").success, false);
  assert.equal(amount.safeParse("-0.005").success, false);
});
