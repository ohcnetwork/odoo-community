import { add, multiply } from "@/lib/decimal";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { MonetaryDisplay } from "@/components/ui/monetary-display";

import { useTranslation } from "@/hooks/useTranslation";

interface DenominationInputProps {
  currency: string | null;
  values: number[];
  value: Record<string, number>;
  onChange: (value: Record<string, number>) => void;
  disabled?: boolean;
}

export default function DenominationInput({
  values,
  currency,
  value,
  onChange,
  disabled = false,
}: DenominationInputProps) {
  const { t } = useTranslation();

  const handleDenominationChange = (denom: number, count: string) => {
    const numCount = Number(count);
    if (!Number.isSafeInteger(numCount) || numCount < 0) return;
    const newValue = { ...value };

    if (numCount > 0) {
      newValue[denom.toString()] = numCount;
    } else {
      delete newValue[denom.toString()];
    }

    onChange(newValue);
  };

  return (
    <div className="space-y-4">
      <Label className="text-base font-medium">
        {t("denomination_breakdown")}
      </Label>
      <div className="grid grid-cols-2 gap-3">
        {values.map((denom) => (
          <div key={denom} className="flex items-center gap-2">
            <span className="min-w-16 text-sm font-medium text-gray-600">
              <MonetaryDisplay currency={currency} amount={denom} />
            </span>
            <span className="text-gray-400">×</span>
            <Input
              type="number"
              min="0"
              value={value[denom.toString()] || ""}
              onChange={(e) => handleDenominationChange(denom, e.target.value)}
              placeholder="0"
              className="h-9 w-20"
              disabled={disabled}
            />
          </div>
        ))}
      </div>
      <div className="flex justify-end border-t pt-3">
        <div className="text-right">
          <span className="text-sm text-gray-500">{t("total")}: </span>
          <span className="text-lg font-semibold">
            <MonetaryDisplay
              amount={add(
                ...Object.entries(value).map((factors) => multiply(...factors)),
              )}
              currency={currency}
            />
          </span>
        </div>
      </div>
    </div>
  );
}
