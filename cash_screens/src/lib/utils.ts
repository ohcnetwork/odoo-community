import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export const formatDateTime = (dateString: string | null) => {
  if (!dateString) return "-";
  return new Date(
    /[+-]\d\d:\d\d$|Z$/i.test(dateString) ? dateString : dateString + "Z",
  ).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
};
