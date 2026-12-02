type OvernightToggleProps = {
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  /** Extra sentence for a working order, where routing cannot change in place. */
  detail?: string;
};

export default function OvernightToggle({
  checked,
  onChange,
  disabled,
  detail,
}: OvernightToggleProps) {
  return (
    <label className="modify-rth-toggle">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        data-testid="overnight-toggle"
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="modify-rth-label">OVERNIGHT</span>
      <span className="modify-rth-hint">
        20:00-03:50 ET. Limit, DAY or GTC.
        {detail ? ` ${detail}` : ""}
      </span>
    </label>
  );
}
