/** Route a branch between card edges, in coordinates relative to the SVG. */
export function builderBranchPath(parent: DOMRect, child: DOMRect, origin: DOMRect, rightward: boolean): string {
  const py = parent.top + parent.height / 2 - origin.top;
  const cy = child.top + child.height / 2 - origin.top;
  if (rightward && child.left >= parent.right) {
    const px = parent.right - origin.left, cx = child.left - origin.left;
    const middle = (px + cx) / 2;
    return `M${px},${py} C${middle},${py} ${middle},${cy} ${cx},${cy}`;
  }
  // The indented tree places children below their parent. Route around the
  // left edges so the connector does not pass through either card's face.
  const px = parent.left - origin.left, cx = child.left - origin.left;
  const outside = Math.min(px, cx) - 14;
  return `M${px},${py} H${outside} V${cy} H${cx}`;
}
