import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeftRight,
  CheckIcon,
  CircleAlert,
  CircleCheck,
  CrossIcon,
  Loader,
  TriangleAlert,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { isPositive, isZero } from "@/lib/decimal";
import { mutate } from "@/lib/request";
import { query } from "@/lib/request";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { MonetaryDisplay, formatMoney } from "@/components/ui/monetary-display";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";

import { useTranslation } from "@/hooks/useTranslation";

import { CounterData, SessionData } from "@/types/cashSession";
import cashSessionApi from "@/types/cashSessionApi";

interface CloseSessionSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  facilityId: string;
  session: SessionData;
  onSessionClosed: () => void;
  onTransferClick?: () => void;
}

type CloseAction = "close_with_balance" | "transfer_all";

export default function CloseSessionSheet({
  open,
  onOpenChange,
  facilityId,
  session,
  onSessionClosed,
  onTransferClick,
}: CloseSessionSheetProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [acknowledgedBalance, setAcknowledgedBalance] = useState(false);
  const [selectedAction, setSelectedAction] =
    useState<CloseAction>("transfer_all");

  const hasBalance = !isZero(session.expected_amount);
  const hasPendingOutgoing = session.pending_outgoing_count > 0;
  const hasPendingIncoming = session.pending_incoming_count > 0;
  const hasPendingTransfers = hasPendingOutgoing || hasPendingIncoming;

  // Get all counters to show transfer options
  const { data: countersResponse } = useQuery({
    queryKey: ["cash-counters", facilityId, session.external_user_id],
    queryFn: query(cashSessionApi.listCounters, {
      pathParams: { facilityId: facilityId },
    }),
    enabled: open && hasBalance,
  });

  // Find available destinations for transfer
  const availableDestinations =
    countersResponse?.counters?.filter((c) =>
      c.open_sessions.some(
        (s) => s.external_user_id !== session.external_user_id,
      ),
    ) ?? [];

  const hasMainCash = availableDestinations.some((c) => c.is_main_cash);
  const hasOtherSessions =
    isPositive(session.expected_amount) && availableDestinations.length > 0;
  const action = hasOtherSessions ? selectedAction : "close_with_balance";

  const { mutate: closeSession, isPending } = useMutation({
    mutationFn: mutate(cashSessionApi.closeSession, {
      pathParams: { facilityId: facilityId },
    }),
    onSuccess: () => {
      toast.success(t("session_closed_successfully"));
      queryClient.invalidateQueries({
        queryKey: ["cash-counters", facilityId],
      });
      queryClient.invalidateQueries({ queryKey: ["cash-session-current"] });
      queryClient.invalidateQueries({ queryKey: ["cash-sessions"] });
      setAcknowledgedBalance(false);
      setSelectedAction("transfer_all");
      onSessionClosed();
    },
    onError: () => {
      toast.error(t("failed_to_close_session"));
    },
  });

  const handleClose = () => {
    closeSession({
      counter_x_care_id: session.counter_x_care_id,
    });
  };

  const handleTransferAndClose = () => {
    onOpenChange(false);
    onTransferClick?.();
  };

  const canClose =
    !hasBalance || (action === "close_with_balance" && acknowledgedBalance);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="sm:max-w-lg overflow-y-auto">
        <SheetHeader>
          <SheetTitle className="flex items-center gap-2">
            <CrossIcon className="size-5 text-red-500" />
            {t("close_session")}
          </SheetTitle>
          <SheetDescription>
            {t("close_session_description", { counter: session.counter_name })}
          </SheetDescription>
        </SheetHeader>

        <div className="space-y-6 py-6">
          {/* Current Balance Display */}
          <div
            className={`rounded-lg p-4 ${
              hasBalance
                ? "bg-amber-50 border border-amber-200"
                : "bg-green-50 border border-green-200"
            }`}
          >
            <p className="text-sm text-gray-600">{t("current_balance")}</p>
            <p
              className={`text-2xl font-bold ${
                hasBalance ? "text-amber-700" : "text-green-700"
              }`}
            >
              <MonetaryDisplay
                currency={session.currency}
                amount={session.expected_amount}
              />
            </p>
            {!hasBalance && (
              <p className="text-sm text-green-600 mt-1 flex items-center gap-1">
                <CheckIcon className="size-4" />
                {t("no_outstanding_balance")}
              </p>
            )}
          </div>

          {/* Pending Transfers Warning */}
          {hasPendingTransfers && (
            <Alert variant="destructive">
              <TriangleAlert className="size-4" />
              <AlertTitle>{t("pending_transfers_exist")}</AlertTitle>
              <AlertDescription className="space-y-2">
                <p>{t("pending_transfers_warning")}</p>
                <ul className="list-disc list-inside text-sm space-y-1">
                  {hasPendingOutgoing && (
                    <li>
                      {t("pending_outgoing_transfers", {
                        count: session.pending_outgoing_count,
                      })}
                    </li>
                  )}
                  {hasPendingIncoming && (
                    <li>
                      {t("pending_incoming_transfers", {
                        count: session.pending_incoming_count,
                      })}
                    </li>
                  )}
                </ul>
              </AlertDescription>
            </Alert>
          )}

          {/* If balance exists, show options */}
          {hasBalance && (
            <>
              {/* Warning about balance */}
              <Alert variant="destructive">
                <TriangleAlert className="size-4" />
                <AlertTitle>{t("balance_warning_title")}</AlertTitle>
                <AlertDescription>
                  {t("balance_warning_description", {
                    amount: formatMoney(
                      session.expected_amount,
                      session.currency,
                    ),
                  })}
                </AlertDescription>
              </Alert>

              {/* Action Selection */}
              <div className="space-y-4">
                <Label className="text-base font-medium">
                  {t("how_to_handle_balance")}
                </Label>
                <RadioGroup
                  value={action}
                  onValueChange={(value) =>
                    setSelectedAction(value as CloseAction)
                  }
                  className="space-y-3"
                >
                  {hasOtherSessions && (
                    <label className="flex items-start gap-3 rounded-lg border-2 border-primary/50 bg-primary/5 p-4 cursor-pointer hover:bg-primary/10 transition-colors">
                      <RadioGroupItem value="transfer_all" className="mt-1" />
                      <div className="flex-1">
                        <div className="flex items-center gap-2">
                          <span className="font-medium">
                            {t("transfer_balance_first")}
                          </span>
                        </div>
                        <p className="text-sm text-gray-500 mt-1">
                          {hasMainCash
                            ? t("transfer_to_main_cash_description")
                            : t("transfer_to_other_session_description")}
                        </p>
                        {/* Show available destinations */}
                        <div className="mt-3 space-y-1">
                          <p className="text-xs text-gray-500 font-medium">
                            {t("available_destinations")}:
                          </p>
                          <div className="flex flex-wrap gap-2">
                            {availableDestinations
                              .slice(0, 3)
                              .map((counter: CounterData) => (
                                <Badge
                                  key={counter.id}
                                  variant={
                                    counter.is_main_cash
                                      ? "primary"
                                      : "secondary"
                                  }
                                  className="text-xs"
                                >
                                  {counter.name}
                                  {counter.is_main_cash &&
                                    ` (${t("main_cash")})`}
                                </Badge>
                              ))}
                            {availableDestinations.length > 3 && (
                              <Badge variant="outline" className="text-xs">
                                +{availableDestinations.length - 3} {t("more")}
                              </Badge>
                            )}
                          </div>
                        </div>
                      </div>
                    </label>
                  )}

                  <label className="flex items-start gap-3 rounded-lg border border-red-200 bg-red-50/50 p-4 cursor-pointer hover:bg-red-50 transition-colors">
                    <RadioGroupItem
                      value="close_with_balance"
                      className="mt-1"
                    />
                    <div className="flex-1">
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-red-700">
                          {t("close_with_outstanding_balance")}
                        </span>
                      </div>
                      <p className="text-sm text-red-600 mt-1">
                        {t("close_with_balance_warning")}
                      </p>
                    </div>
                  </label>
                </RadioGroup>
              </div>

              {/* Balance confirmation for closing with balance */}
              {action === "close_with_balance" && (
                <div className="space-y-4">
                  <Alert className="bg-red-50 border-red-300">
                    <CircleAlert className="size-4 text-red-600" />
                    <AlertTitle className="text-red-800">
                      {t("balance_acknowledgment_required")}
                    </AlertTitle>
                  </Alert>

                  <div className="flex items-start gap-3 rounded-lg border-2 border-red-300 p-4 bg-red-50">
                    <Checkbox
                      id="acknowledge-balance"
                      checked={acknowledgedBalance}
                      onCheckedChange={(checked) =>
                        setAcknowledgedBalance(checked === true)
                      }
                    />
                    <Label
                      htmlFor="acknowledge-balance"
                      className="text-sm text-red-800 cursor-pointer leading-relaxed"
                    >
                      {t("acknowledge_balance_checkbox", {
                        amount: formatMoney(
                          session.expected_amount,
                          session.currency,
                        ),
                      })}
                    </Label>
                  </div>
                </div>
              )}
            </>
          )}

          {/* No balance - simple close */}
          {!hasBalance && !hasPendingTransfers && (
            <div className="rounded-lg border border-green-200 bg-green-50 p-4">
              <div className="flex items-center gap-2 text-green-700">
                <CircleCheck className="size-5" />
                <span className="font-medium">{t("ready_to_close")}</span>
              </div>
              <p className="text-sm text-green-600 mt-1">
                {t("no_balance_close_description")}
              </p>
            </div>
          )}

          {/* Session Summary */}
          <div className="rounded-lg border bg-gray-50 p-4 space-y-3">
            <h4 className="font-medium text-gray-900">
              {t("session_summary")}
            </h4>
            <div className="grid grid-cols-2 gap-3 text-sm">
              <div>
                <span className="text-gray-500">{t("opening_balance")}</span>
                <p className="font-medium">
                  <MonetaryDisplay
                    currency={session.currency}
                    amount={session.opening_balance}
                  />
                </p>
              </div>
              <div>
                <span className="text-gray-500">{t("payments_collected")}</span>
                <p className="font-medium">{session.payment_count}</p>
              </div>
              <div>
                <span className="text-gray-500">{t("current_balance")}</span>
                <p
                  className={`font-medium ${hasBalance ? "text-amber-600" : "text-green-600"}`}
                >
                  <MonetaryDisplay
                    currency={session.currency}
                    amount={session.expected_amount}
                  />
                </p>
              </div>
            </div>
          </div>
        </div>

        <SheetFooter className="gap-2 flex-col sm:flex-row">
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            className="w-full sm:w-auto"
          >
            {t("cancel")}
          </Button>

          {hasBalance && action === "transfer_all" ? (
            <Button
              type="button"
              onClick={handleTransferAndClose}
              className="w-full sm:w-auto"
            >
              <ArrowLeftRight className="mr-2 size-4" />
              {t("transfer_funds")}
            </Button>
          ) : (
            <Button
              type="button"
              variant={hasBalance ? "destructive" : "default"}
              onClick={handleClose}
              disabled={isPending || !canClose || hasPendingTransfers}
              className="w-full sm:w-auto"
            >
              {isPending ? (
                <>
                  <Loader className="mr-2 size-4 animate-spin" />
                  {t("closing")}
                </>
              ) : (
                <>
                  <CrossIcon className="mr-2 size-4" />
                  {t("close_session")}
                </>
              )}
            </Button>
          )}
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}
