import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftRight, Info, Loader } from "lucide-react";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import {
  ACCOUNTING_PRECISION,
  add,
  isGreaterThan,
  isPositive,
  multiply,
  round,
  zodDecimal,
} from "@/lib/decimal";
import { mutate } from "@/lib/request";
import { query } from "@/lib/request";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { MonetaryDisplay } from "@/components/ui/monetary-display";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Switch } from "@/components/ui/switch";

import { useTranslation } from "@/hooks/useTranslation";

import useAuthUser from "@/state/use-Auth";
import { CounterData, SessionData } from "@/types/cashSession";
import cashSessionApi from "@/types/cashSessionApi";
import cashTransferApi from "@/types/cashTransferApi";

import DenominationInput from "./DenominationInput";

const formSchema = z.object({
  to_session_id: z.number().positive("Please select a destination"),
  amount: zodDecimal({ min: 0 }),
  use_denominations: z.boolean(),
});

type FormValues = z.infer<typeof formSchema>;

interface CreateTransferSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  facilityId: string;
  session: SessionData;
}

export default function CreateTransferSheet({
  open,
  onOpenChange,
  facilityId,
  session,
}: CreateTransferSheetProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const [denominations, setDenominations] = useState<Record<string, number>>(
    {},
  );

  // Get all counters to find other open sessions
  const { data: countersResponse } = useQuery({
    queryKey: ["cash-counters", facilityId, user.id],
    queryFn: query(cashSessionApi.listCounters, {
      pathParams: { facilityId: facilityId },
    }),
    enabled: open,
  });

  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      to_session_id: 0,
      amount: "0",
      use_denominations: false,
    },
  });

  const useDenominations = form.watch("use_denominations");
  const amount = form.watch("amount");
  const availableBalance = session.available_balance ?? session.expected_amount;
  const values = (session.denominations ?? []).map(Number);

  const { mutate: createTransfer, isPending } = useMutation({
    mutationFn: mutate(cashTransferApi.createTransfer, {
      pathParams: { facilityId: facilityId },
    }),
    onSuccess: () => {
      toast.success(t("transfer_created_successfully"));
      queryClient.invalidateQueries({ queryKey: ["cash-transfers"] });
      queryClient.invalidateQueries({ queryKey: ["cash-session-current"] });
      queryClient.invalidateQueries({ queryKey: ["cash-transfers-pending"] });
      queryClient.invalidateQueries({ queryKey: ["cash-transfers-sent"] });
      form.reset();
      setDenominations({});
      onOpenChange(false);
    },
    onError: () => {
      toast.error(t("failed_to_create_transfer"));
    },
  });

  const onSubmit = (values: FormValues) => {
    const selectedTarget = countersResponse?.counters
      ?.flatMap((c) => c.open_sessions)
      .find((s) => s.session_id === values.to_session_id);

    if (!selectedTarget) {
      toast.error(t("invalid_destination"));
      return;
    }

    createTransfer({
      from_counter_x_care_id: session.counter_x_care_id,
      to_session_id: String(values.to_session_id),
      amount: round(values.amount),
      denominations: values.use_denominations ? denominations : undefined,
    });
  };

  // Get counters with open sessions (excluding current user's sessions)
  const availableDestinations =
    countersResponse?.counters
      ?.map((c) => ({
        ...c,
        open_sessions: c.open_sessions.filter(
          (s) => s.external_user_id !== user.id && s.session_id !== session.id,
        ),
      }))
      .filter((c) => c.open_sessions.length > 0) ?? [];

  // Handle denomination change
  const handleDenominationChange = (
    newDenominations: Record<string, number>,
  ) => {
    setDenominations(newDenominations);
    if (useDenominations) {
      const total = add(
        ...Object.entries(newDenominations).map(([denom, count]) =>
          multiply(denom, count),
        ),
      );
      form.setValue("amount", round(total), { shouldValidate: true });
    }
  };

  return (
    <Sheet
      open={open}
      onOpenChange={(isOpen) => {
        if (!isOpen) {
          form.reset();
          setDenominations({});
        }
        onOpenChange(isOpen);
      }}
    >
      <SheetContent className="sm:max-w-lg overflow-y-auto">
        <SheetHeader>
          <SheetTitle>{t("transfer_cash")}</SheetTitle>
          <SheetDescription>{t("transfer_cash_description")}</SheetDescription>
        </SheetHeader>

        <Form {...form}>
          <form
            onSubmit={form.handleSubmit(onSubmit)}
            className="space-y-6 py-6"
          >
            {/* Current Balance Info */}
            <div className="rounded-lg bg-gray-50 p-4">
              <p className="text-sm text-gray-500">{t("available_balance")}</p>
              <p className="text-2xl font-bold text-gray-900">
                <MonetaryDisplay
                  currency={session.currency}
                  amount={availableBalance}
                />
              </p>
            </div>

            {/* Destination Selection */}
            <FormField
              control={form.control}
              name="to_session_id"
              render={({ field }) => (
                <FormItem>
                  <FormLabel className="text-base">
                    {t("transfer_to")}
                  </FormLabel>
                  <FormControl>
                    {availableDestinations.length > 0 ? (
                      <RadioGroup
                        onValueChange={(value) =>
                          field.onChange(parseInt(value, 10))
                        }
                        value={
                          field.value != null ? String(field.value) : undefined
                        }
                      >
                        {availableDestinations.map((counter: CounterData) =>
                          counter.open_sessions.map((openSession) => (
                            <label
                              key={openSession.session_id}
                              className="flex items-center gap-3 rounded-lg border p-1 cursor-pointer hover:bg-gray-50 transition-colors"
                            >
                              <RadioGroupItem
                                value={String(openSession.session_id)}
                              />
                              <div className="flex-1">
                                <span className="font-medium">
                                  {counter.name}
                                </span>
                                {counter.is_main_cash && (
                                  <Badge
                                    variant="secondary"
                                    className="ml-2 text-xs"
                                  >
                                    {t("main_cash")}
                                  </Badge>
                                )}
                                <span className="text-sm text-gray-500 pl-2">
                                  {openSession.external_user_name}
                                </span>
                              </div>
                            </label>
                          )),
                        )}
                      </RadioGroup>
                    ) : (
                      <div className="rounded-lg border border-dashed p-6 text-center">
                        <Info className="mx-auto size-8 text-gray-400" />
                        <p className="mt-2 text-sm text-gray-500">
                          {t("no_active_sessions_for_transfer")}
                        </p>
                      </div>
                    )}
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            {availableDestinations.length > 0 && (
              <>
                {values.length > 0 && (
                  <FormField
                    control={form.control}
                    name="use_denominations"
                    render={({ field }) => (
                      <FormItem className="flex items-center justify-between rounded-lg border p-3">
                        <div>
                          <FormLabel className="text-base">
                            {t("enter_denominations")}
                          </FormLabel>
                          <p className="text-sm text-gray-500">
                            {t("enter_denominations_description")}
                          </p>
                        </div>
                        <FormControl>
                          <Switch
                            checked={field.value}
                            onCheckedChange={(checked) => {
                              field.onChange(checked);
                              if (checked) {
                                setDenominations({});
                                form.setValue("amount", "0", {
                                  shouldValidate: true,
                                });
                              }
                            }}
                          />
                        </FormControl>
                      </FormItem>
                    )}
                  />
                )}

                {/* Denomination Input */}
                {useDenominations && (
                  <DenominationInput
                    values={values}
                    currency={session.currency}
                    value={denominations}
                    onChange={handleDenominationChange}
                  />
                )}

                {/* Amount Input (manual entry when not using denominations) */}
                {!useDenominations && (
                  <FormField
                    control={form.control}
                    name="amount"
                    render={({ field }) => (
                      <FormItem>
                        <FormLabel>
                          {t("transfer_amount")} {session.currency}
                        </FormLabel>
                        <FormControl>
                          <div className="relative">
                            <Input
                              type="number"
                              min="0"
                              step={10 ** -ACCOUNTING_PRECISION}
                              max={availableBalance}
                              {...field}
                              onChange={(e) =>
                                field.onChange(e.target.value || "0")
                              }
                            />
                          </div>
                        </FormControl>
                        <FormMessage />
                      </FormItem>
                    )}
                  />
                )}

                {/* Validation warning */}
                {isGreaterThan(amount, availableBalance) && (
                  <p className="text-sm text-red-500">
                    {t("transfer_exceeds_balance")}
                  </p>
                )}

                <SheetFooter className="gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => onOpenChange(false)}
                  >
                    {t("cancel")}
                  </Button>
                  <Button
                    type="submit"
                    disabled={
                      isPending ||
                      !form.formState.isValid ||
                      isGreaterThan(amount, availableBalance) ||
                      !isPositive(amount)
                    }
                  >
                    {isPending ? (
                      <>
                        <Loader className="mr-2 size-4 animate-spin" />
                        {t("creating")}
                      </>
                    ) : (
                      <>
                        <ArrowLeftRight className="mr-2 size-4" />
                        {t("create_transfer")}
                      </>
                    )}
                  </Button>
                </SheetFooter>
              </>
            )}
          </form>
        </Form>
      </SheetContent>
    </Sheet>
  );
}
