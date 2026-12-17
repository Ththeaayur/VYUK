from PySide6.QtWidgets import QAbstractScrollArea, QScroller


def enable_touch_scrolling(root):
    if root is None:
        return 0
    areas = []
    if isinstance(root, QAbstractScrollArea):
        areas.append(root)
    areas.extend(root.findChildren(QAbstractScrollArea))
    enabled = 0
    for area in areas:
        try:
            viewport = area.viewport()
            if viewport.property("vyuk_touch_scroll"):
                continue
            QScroller.grabGesture(
                viewport, QScroller.ScrollerGestureType.TouchGesture)
            viewport.setProperty("vyuk_touch_scroll", True)
            enabled += 1
        except Exception:
            continue
    return enabled
