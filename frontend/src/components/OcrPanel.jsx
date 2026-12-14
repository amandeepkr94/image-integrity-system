import { assetUrl } from "../lib/api";
import { Card, Disclaimer, Pill } from "./ui";

const TYPE_SWATCH = {
  "Text Block": "bg-cyan-400",
  Stamp: "bg-amber-400",
  Watermark: "bg-pink-400",
};

export default function OcrPanel({ ocr, originalPreviewUrl }) {
  if (!ocr) return null;

  if (!ocr.available) {
    return (
      <Card title="Embedded Text & OCR">
        <p className="text-sm text-slate-400">{ocr.message || "Text recognition is unavailable for this image."}</p>
      </Card>
    );
  }

  const regions = ocr.regions || [];
  const imageUrl = assetUrl(ocr.annotated_image_url) || originalPreviewUrl;

  return (
    <Card
      title="Embedded Text & OCR"
      subtitle="Recognized text and estimated region types"
    >
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {Object.entries(ocr.counts || {}).map(([type, count]) => (
          <Pill key={type}>
            <span className={`h-2 w-2 rounded-full ${TYPE_SWATCH[type] || "bg-slate-400"}`} />
            {type}: {count}
          </Pill>
        ))}
        {regions.length === 0 && <Pill>No text recognized</Pill>}
      </div>

      {regions.length > 0 && (
        <>
          <div className="aspect-video max-h-[420px] w-full overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
            {imageUrl && (
              <img src={imageUrl} alt="Detected text regions" className="h-full w-full object-contain" />
            )}
          </div>

          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="text-xs uppercase text-slate-500">
                  <th className="pb-2 pr-3">Type</th>
                  <th className="pb-2 pr-3">OCR confidence</th>
                  <th className="pb-2 pr-3 whitespace-nowrap">Position (x, y, w, h)</th>
                  <th className="pb-2">Extracted text</th>
                </tr>
              </thead>
              <tbody>
                {regions.map((region, i) => (
                  <tr key={i} className="border-t border-slate-800 align-top">
                    <td className="py-2 pr-3">
                      <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-slate-200">
                        <span
                          className={`h-2 w-2 rounded-full ${TYPE_SWATCH[region.type] || "bg-slate-400"}`}
                        />
                        {region.type}
                      </span>
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap text-slate-400">{region.confidence == null ? "—" : `${region.confidence}%`}</td>
                    <td className="py-2 pr-3 whitespace-nowrap font-mono text-xs text-slate-500">
                      {region.x}, {region.y}, {region.width}, {region.height}
                    </td>
                    <td className="py-2 text-slate-300">{region.text}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <Disclaimer>Region labels describe the appearance of the text. OCR confidence applies to the recognized text.</Disclaimer>
    </Card>
  );
}
