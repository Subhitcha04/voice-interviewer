import Link from "next/link";
import { Icon } from "./Icon";
export function NewInterviewButton() { return <Link href="/new" className="cta"><Icon name="plus" size={20} />New interview</Link>; }
