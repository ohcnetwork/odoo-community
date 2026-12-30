import Decimal from "decimal.js";

import { ACCOUNTING_PRECISION, toNumber } from "@/lib/decimal";

export function formatMoney(
  amount: string | number | Decimal,
  currency: string | null,
) {
  const options: Intl.NumberFormatOptions = {
    minimumFractionDigits: ACCOUNTING_PRECISION,
    maximumFractionDigits: ACCOUNTING_PRECISION,
  };
  if (currency) {
    options.style = "currency";
    options.currency = currency;
  }
  return new Intl.NumberFormat(undefined, options).format(toNumber(amount));
}

export function MonetaryDisplay({
  amount,
  currency,
}: {
  amount: string | number | Decimal;
  currency: string | null;
}) {
  return (
    <data data-slot="monetary-value" value={amount.toString()}>
      {formatMoney(amount, currency)}
    </data>
  );
}
