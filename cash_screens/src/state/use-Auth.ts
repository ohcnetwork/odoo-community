import { useContext } from "react";

export interface AuthContextType {
  user?: { id: string };
}

export default function useAuthUser() {
  const context = useContext(window.AuthUserContext);
  if (!context?.user) {
    throw new Error("Cash management requires an authenticated CARE user");
  }
  return context.user;
}
