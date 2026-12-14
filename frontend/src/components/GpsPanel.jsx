import { useState } from "react";
import { Card, Field } from "./ui";

const GOOGLE_MAPS_KEY = import.meta.env.VITE_GOOGLE_MAPS_API_KEY || "";

// Viewport half-widths (degrees) for the OpenStreetMap embed - roughly a
// neighbourhood-level view, close to zoom 15 on Google.
const OSM_BBOX_LON = 0.01;
const OSM_BBOX_LAT = 0.005;

function osmEmbedUrl(latitude, longitude) {
  const bbox = [
    longitude - OSM_BBOX_LON, latitude - OSM_BBOX_LAT,
    longitude + OSM_BBOX_LON, latitude + OSM_BBOX_LAT,
  ].map((v) => v.toFixed(6)).join(",");
  return `https://www.openstreetmap.org/export/embed.html?bbox=${bbox}&layer=mapnik&marker=${latitude},${longitude}`;
}

export default function GpsPanel({ gps }) {
  // Google Maps Embed when a key is present, OpenStreetMap's own key-free
  // embed otherwise - no map library shipped in the bundle either way.
  const canEmbedGoogle = Boolean(GOOGLE_MAPS_KEY && gps?.map_embed_available);
  const [useGoogle, setUseGoogle] = useState(canEmbedGoogle);

  if (!gps) return null;

  if (!gps.available) {
    return (
      <Card title="GPS & Geolocation Intelligence">
        <p className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-950/40 p-3 text-sm text-slate-400">
          <span>⚠</span> {gps.message}
        </p>
      </Card>
    );
  }

  const { latitude, longitude } = gps;
  const googleSrc =
    `https://www.google.com/maps/embed/v1/place?key=${encodeURIComponent(GOOGLE_MAPS_KEY)}` +
    `&q=${latitude},${longitude}&zoom=15`;

  return (
    <Card title="GPS & Geolocation Intelligence">
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <div>
          <Field label="Latitude" value={latitude} />
          <Field label="Longitude" value={longitude} />
          <Field label="Altitude" value={gps.altitude_m !== null ? `${gps.altitude_m} m` : null} />
          <Field label="Direction" value={gps.direction_deg !== null ? `${gps.direction_deg}°` : null} />
          <Field label="GPS timestamp (UTC)" value={gps.timestamp_utc} />
          <Field label="Reverse-geocoded place" value={gps.place_name} />
          <a
            href={`https://www.google.com/maps/search/?api=1&query=${latitude},${longitude}`}
            target="_blank"
            rel="noreferrer"
            className="mt-2 inline-block text-xs text-cyan-400 hover:underline"
          >
            Open in Google Maps →
          </a>
        </div>

        <div>
          <div className="h-56 overflow-hidden rounded-xl border border-slate-800">
            {useGoogle ? (
              <iframe
                title="Device location (Google Maps)"
                src={googleSrc}
                className="h-full w-full border-0"
                loading="lazy"
                referrerPolicy="no-referrer-when-downgrade"
                allowFullScreen
              />
            ) : (
              <iframe
                title="Device location (OpenStreetMap)"
                src={osmEmbedUrl(latitude, longitude)}
                className="h-full w-full border-0"
                loading="lazy"
                referrerPolicy="no-referrer-when-downgrade"
              />
            )}
          </div>
          {/* The OSM embed carries its own attribution inside the iframe. */}
          {canEmbedGoogle && (
            <button
              type="button"
              onClick={() => setUseGoogle((v) => !v)}
              className="mt-2 text-xs text-slate-400 transition-colors hover:text-cyan-300"
            >
              Switch to {useGoogle ? "OpenStreetMap" : "Google Maps"}
            </button>
          )}
        </div>
      </div>
    </Card>
  );
}
