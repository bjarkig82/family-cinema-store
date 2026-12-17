import type { Kind, Rating, ScreenwiseGuidance } from "../types";
import { External, Icon, safeLink } from "./ui";

const ageNumber = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });

function communityAge(age: number, count: number) {
  return `Age ${ageNumber.format(age)} average · ${count.toLocaleString()} ${count === 1 ? "review" : "reviews"}`;
}

export default function ContentGuidance({
  title, kind, screenwise, commonSense,
}: {
  title: string;
  kind: Kind;
  screenwise?: ScreenwiseGuidance | null;
  commonSense?: Rating;
}) {
  const search = "https://www.commonsensemedia.org/search/" +
    encodeURIComponent(title + (kind === "tv" ? " show" : " movie"));
  const review = safeLink(commonSense?.source_url);
  const ages: [string, string][] = [];
  if (review && commonSense?.status === "known") {
    if (commonSense.recommended_age != null)
      ages.push(["Common Sense Says", `Age ${commonSense.recommended_age}+`]);
    if (commonSense.parents_age != null && commonSense.parents_count != null)
      ages.push(["Parents Say", communityAge(commonSense.parents_age, commonSense.parents_count)]);
    if (commonSense.kids_age != null && commonSense.kids_count != null)
      ages.push(["Kids Say", communityAge(commonSense.kids_age, commonSense.kids_count)]);
  }
  return (
    <section className="panel content-guidance">
      <h2><Icon name="shield" />Content guidance</h2>
      {screenwise && (
        <section>
          <h3>Screenwise</h3>
          <div className="button-row">
            {screenwise.age_low != null && screenwise.age_high != null && (
              <strong>Ages {screenwise.age_low}–{screenwise.age_high}</strong>
            )}
            {screenwise.wise_score != null && <span>WISE score {screenwise.wise_score}/100</span>}
          </div>
          <External href={screenwise.source_url}>Read Screenwise review <Icon name="external" /></External>
        </section>
      )}
      <section>
        {ages.length > 0 && (
          <>
            <h3>Common Sense Media</h3>
            {kind === "tv" && <p className="hint">Series guidance</p>}
            <dl>
              {ages.map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
            {!!commonSense?.descriptors?.length && (
              <ul>{commonSense.descriptors.map((text) => <li key={text}>{text}</li>)}</ul>
            )}
          </>
        )}
        {!review && <p className="hint">No Common Sense review yet.</p>}
        <External href={review ?? search}>
          {review ? "Read Common Sense Media review" : "Search Common Sense Media"} <Icon name="external" />
        </External>
      </section>
    </section>
  );
}
