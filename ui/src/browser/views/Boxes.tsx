import type { MediaBox } from "../../api/media";

export function Boxes({ boxes }: { boxes: readonly MediaBox[] }) {
  return (
    <>
      {boxes.map(({ box: [left, top, right, bottom], text }, index) => (
        <span
          key={index}
          className="place-box"
          title={text}
          style={{
            left: `${left / 10}%`,
            top: `${top / 10}%`,
            width: `${Math.max(0.5, (right - left) / 10)}%`,
            height: `${Math.max(0.5, (bottom - top) / 10)}%`,
          }}
        />
      ))}
    </>
  );
}
