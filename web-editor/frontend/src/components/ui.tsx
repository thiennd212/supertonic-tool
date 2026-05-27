// Minimal shadcn-style primitives (handwritten for KISS).
import { type ButtonHTMLAttributes, type InputHTMLAttributes, type SelectHTMLAttributes, type TextareaHTMLAttributes, forwardRef } from "react";

function cn(...parts: (string | false | null | undefined)[]) {
  return parts.filter(Boolean).join(" ");
}

export const Button = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "ghost" | "danger" }>(
  ({ className, variant = "primary", ...props }, ref) => (
    <button
      ref={ref}
      className={cn(
        "px-3 py-1.5 rounded-md text-sm font-medium transition disabled:opacity-40 disabled:cursor-not-allowed",
        variant === "primary" && "bg-indigo-600 hover:bg-indigo-500 text-white",
        variant === "secondary" && "bg-slate-700 hover:bg-slate-600 text-slate-100",
        variant === "ghost" && "hover:bg-slate-800 text-slate-300",
        variant === "danger" && "bg-rose-600 hover:bg-rose-500 text-white",
        className,
      )}
      {...props}
    />
  ),
);
Button.displayName = "Button";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        "px-2 py-1 bg-slate-900 border border-slate-700 rounded text-sm text-slate-100",
        "focus:outline-none focus:ring-1 focus:ring-indigo-500 focus:border-indigo-500",
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = "Input";

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, ...props }, ref) => (
    <textarea
      ref={ref}
      className={cn(
        "px-2 py-1 bg-slate-900 border border-slate-700 rounded text-sm text-slate-100 w-full resize-none",
        "focus:outline-none focus:ring-1 focus:ring-indigo-500 focus:border-indigo-500",
        className,
      )}
      {...props}
    />
  ),
);
Textarea.displayName = "Textarea";

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(
  ({ className, children, ...props }, ref) => (
    <select
      ref={ref}
      className={cn(
        "px-2 py-1 bg-slate-900 border border-slate-700 rounded text-sm text-slate-100",
        "focus:outline-none focus:ring-1 focus:ring-indigo-500",
        className,
      )}
      {...props}
    >
      {children}
    </select>
  ),
);
Select.displayName = "Select";

export function Badge({ children, color = "slate" }: { children: React.ReactNode; color?: "slate" | "green" | "amber" | "rose" | "indigo" }) {
  const map = {
    slate: "bg-slate-700 text-slate-200",
    green: "bg-emerald-700 text-emerald-100",
    amber: "bg-amber-700 text-amber-100",
    rose: "bg-rose-700 text-rose-100",
    indigo: "bg-indigo-700 text-indigo-100",
  };
  return <span className={cn("inline-block px-2 py-0.5 rounded text-xs", map[color])}>{children}</span>;
}
