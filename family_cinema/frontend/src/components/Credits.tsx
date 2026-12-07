import { useState } from "react";

// The “Alt short (blue)” SVG from https://www.themoviedb.org/about/logos-attribution.
const tmdbLogo = "https://www.themoviedb.org/assets/v4/logos/v2/blue_short-8e7b30f73a4020692ccca9c88bafe5dcb6f8a62a4c6bc55cd9ba82bb2cd95f6c.svg";

export default function Credits({ usesTmdb }: { usesTmdb: boolean }) {
  const [logoUnavailable, setLogoUnavailable] = useState(false);
  return (
    <section className="credits" aria-labelledby="credits-heading">
      <h2 id="credits-heading">Credits</h2>
      <a href="https://www.themoviedb.org/" target="_blank" rel="noreferrer">
        {usesTmdb && !logoUnavailable ? (
          <img src={tmdbLogo} alt="TMDB" width={82} loading="lazy"
            referrerPolicy="no-referrer" onError={() => setLogoUnavailable(true)} />
        ) : "TMDB"}
      </a>
      <p className="credit">This product uses the TMDB API but is not endorsed or certified by TMDB.</p>
      <p className="credit">
        IMDb, Metacritic and Rotten Tomatoes critic ratings via{" "}
        <a href="https://www.omdbapi.com/" target="_blank" rel="noreferrer">OMDb API</a>{" "}
        (CC BY-NC 4.0; personal, non-commercial use).
      </p>
      <p className="credit">
        Inter by the Inter Project Authors.{" "}
        <a href="./licenses/Inter-OFL.txt" target="_blank" rel="noreferrer">SIL Open Font License 1.1</a>
      </p>
      <a href="./licenses/frontend.md" target="_blank" rel="noreferrer">Frontend dependency licenses</a>
    </section>
  );
}
