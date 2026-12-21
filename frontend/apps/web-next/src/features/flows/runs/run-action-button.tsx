import { Button, type ButtonProps } from "@astryxdesign/core/Button";
import { cn } from "@/lib/utils";

/** Keep the full action visible when the label needs more than one line. */
export function RunActionButton({ label, className, ...props }: ButtonProps) {
  return (
    <Button
      {...props}
      label={label}
      className={cn(
        "h-auto max-w-full py-1 pointer-coarse:min-h-11",
        props.size === "sm" ? "min-h-(--size-element-sm)" : "min-h-(--size-element-md)",
        className
      )}
    >
      <span className="wrap-anywhere whitespace-normal">{label}</span>
    </Button>
  );
}
