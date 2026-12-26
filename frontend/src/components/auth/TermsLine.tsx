import Link from "next/link";
import { TERMS_OF_USE } from "@/lib/site";

/** Said wherever an account can be made. There is nothing to tick: the account is what they press for. */
export function TermsLine() {
  return <p className="text-sm text-fg-muted">By making an account you agree to the <Link href={TERMS_OF_USE.page} className="link">{TERMS_OF_USE.title}</Link>.</p>;
}
