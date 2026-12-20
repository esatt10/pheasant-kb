export function builderBranchPath(parent: DOMRect, child: DOMRect, origin: DOMRect, rightward: boolean): string {
  const py = parent.top + parent.height / 2 - origin.top;
  const cy = child.top + child.height / 2 - origin.top;
  if (rightward && child.left >= parent.right) {
    const px = parent.right - origin.left, cx = child.left - origin.left;
    const middle = (px + cx) / 2;
    return `M${px},${py} C${middle},${py} ${middle},${cy} ${cx},${cy}`;
  }
  const px = parent.left - origin.left, cx = child.left - origin.left;
  const outside = Math.min(px, cx) - 14;
  return `M${px},${py} H${outside} V${cy} H${cx}`;
}
