(function () {
  var baseHeights = new WeakMap();
  var appliedHeights = new WeakMap();

  window.enableD3StreamAxisLabelRotation = function (root) {
    if (!root) {
      throw new Error('D3Stream axis label rotation requires a root element.');
    }

    function updateLabels() {
      var axes = root.querySelectorAll('.d3stream-axis-x');
      for (var i = 0; i < axes.length; i++) {
        updateAxis(axes[i]);
      }
    }

    function updateAxis(axis) {
      var svg = axis.ownerSVGElement;
      if (!svg) {
        return;
      }

      var height = parseFloat(svg.getAttribute('height')) || 0;
      var baseHeight = baseHeights.get(svg);
      if (baseHeight === undefined || height !== appliedHeights.get(svg)) {
        baseHeight = height;
        baseHeights.set(svg, baseHeight);
      }

      var labels = axis.querySelectorAll('.tick text');
      var widths = [];
      var positions = [];
      var maxWidth = 0;

      for (var i = 0; i < labels.length; i++) {
        labels[i].removeAttribute('transform');
        labels[i].removeAttribute('text-anchor');
        labels[i].removeAttribute('dx');
        labels[i].setAttribute('dy', '0.71em');
        var textWidth = labels[i].getComputedTextLength();
        widths.push(textWidth);
        maxWidth = Math.max(maxWidth, textWidth);

        var tickPosition = labels[i].parentNode.getCTM();
        positions.push(tickPosition ? tickPosition.e : null);
      }

      var gap = Infinity;
      for (var j = 1; j < positions.length; j++) {
        if (positions[j] !== null && positions[j - 1] !== null) {
          gap = Math.min(gap, Math.abs(positions[j] - positions[j - 1]));
        }
      }

      if (gap === Infinity) {
        var axisLine = axis.querySelector('.domain');
        var axisWidth = axisLine
          ? axisLine.getBBox().width
          : svg.getBoundingClientRect().width;
        gap = axisWidth / Math.max(1, labels.length - 1);
      }

      var rotate = maxWidth > gap;
      if (rotate) {
        for (var k = 0; k < labels.length; k++) {
          labels[k].setAttribute('transform', 'rotate(-45)');
          labels[k].setAttribute('text-anchor', 'end');
          labels[k].setAttribute('dx', '-0.5em');
          labels[k].setAttribute('dy', '0.32em');
        }
      }

      var extraHeight = rotate
        ? Math.max(0, Math.ceil(maxWidth * Math.SQRT1_2 + 20 - 30))
        : 0;
      var desiredHeight = baseHeight + extraHeight;
      if (height !== desiredHeight) {
        svg.setAttribute('height', desiredHeight);
      }
      appliedHeights.set(svg, desiredHeight);
    }

    var observer = new MutationObserver(updateLabels);
    observer.observe(root, {
      attributes: true,
      attributeFilter: ['width'],
      childList: true,
      characterData: true,
      subtree: true,
    });
    updateLabels();
    return observer;
  };
}());
