export default function AgeFilter({
  value,
  available,
  onChange,
}: {
  value: string;
  available: boolean;
  onChange: (value: string) => void;
}) {
  return (
    <label>
      Common Sense age
      <select
        aria-label="Maximum recommended age"
        disabled={!available}
        value={available ? value : ""}
        onChange={(e) => onChange(e.target.value)}
      >
        <option value="">Any age</option>
        {Array.from({ length: 19 }, (_, age) => (
          <option key={age} value={age}>
            {age} and under
          </option>
        ))}
      </select>
    </label>
  );
}
