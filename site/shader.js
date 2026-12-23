// Original MIT GLSL ES 1.00 fragment shaders for Open Local Voice Runtime.
// Copyright (c) 2026 Haoyang (Phil) Li. MIT License.
//
// Two companion acoustic shaders sharing harmonic slat and VU refraction geometry:
// 1. HERO_ACOUSTIC_SLATS_FRAG — vertical acoustic harmonic waveform slats paired
//    with quiet-floor VU level-meter refraction behind the opening hero.
// 2. FOOTER_VU_SPOTLIGHT_FRAG — pointer-following studio spotlight over vertical
//    harmonic slats and quiet-floor refraction, adapting to scenario mode
//    (0 = normal stream, 1 = late Rec-A guard pulse, 2 = revoked quiet floor).

export const HERO_ACOUSTIC_SLATS_FRAG = `
precision highp float;

varying vec2 v_uv;

uniform vec2 u_resolution;
uniform float u_time;
uniform vec2 u_pointer;
uniform vec3 u_colorA;
uniform vec3 u_colorB;
uniform vec3 u_bg;
uniform float u_intensity;
uniform float u_isDark;
uniform float u_mode;
uniform float u_angle;
uniform float u_pitch;

float hash21(vec2 p) {
  p = fract(p * vec2(127.1, 311.7));
  p += dot(p, p + 34.23);
  return fract(p.x * p.y);
}

void main() {
  vec2 res = max(u_resolution, vec2(1.0));
  vec2 uv = gl_FragCoord.xy / res;
  float aspect = res.x / res.y;
  vec2 centered = (uv - 0.5) * vec2(aspect, 1.0);

  // Gentle studio slat rotation around vertical acoustic louvers.
  float ca = cos(u_angle);
  float sa = sin(u_angle);
  vec2 rot = vec2(centered.x * ca - centered.y * sa, centered.x * sa + centered.y * ca);

  // Harmonic acoustic standing wave modulating louver refraction.
  float h1 = sin(rot.x * 4.2 - u_time * 0.42);
  float h2 = sin(rot.x * 8.6 + u_time * 0.27) * 0.45;
  float h3 = cos(rot.y * 2.8 - u_time * 0.19) * 0.35;
  float waveSum = (h1 + h2 + h3) * 0.022;

  float slatCoord = (rot.x + waveSum) * u_pitch;
  float slatIndex = floor(slatCoord);
  float cell = fract(slatCoord);

  // Louver bevel profile: crisp acoustic rib edge tapering smoothly.
  float edgeRise = smoothstep(0.0, 0.18, cell);
  float edgeFall = 1.0 - smoothstep(0.24, 0.94, cell);
  float slat = pow(clamp(edgeRise * edgeFall * 1.5, 0.0, 1.0), 1.25);
  float crest = exp(-pow((cell - 0.17) * 12.0, 2.0));

  // Quiet-floor VU meter envelope per slat column.
  float colPhase = slatIndex * 0.37;
  float vuAmp = 0.22
    + 0.28 * (0.5 + 0.5 * sin(colPhase - u_time * 0.55))
    + 0.16 * (0.5 + 0.5 * sin(colPhase * 2.1 + u_time * 0.33));
  float vuDist = abs(uv.y - 0.64);
  float vuBand = exp(-pow(vuDist / max(0.14, vuAmp * 0.52), 2.0));

  // Fine horizontal decibel calibration ticks (quiet studio floor).
  float dbDist = abs(fract(uv.y * 18.0) - 0.5);
  float dbLine = (1.0 - smoothstep(0.0, 0.024, dbDist)) * 0.08 * vuBand;

  // Overhead studio wash with subtle pointer sway.
  vec2 focus = vec2(0.5 + (u_pointer.x - 0.5) * 0.10, 0.66);
  vec2 d = (uv - focus) * vec2(aspect * 0.68, 1.12);
  float dome = exp(-dot(d, d) * 1.32);

  // Side breathing margin into pure ground.
  float horiz = 1.0 - smoothstep(0.30, 0.96, abs(uv.x - 0.5) * 1.88);
  float energy = (slat * 0.72 + crest * 0.38 + dbLine) * dome * mix(0.45, 1.0, vuBand) * mix(0.40, 1.0, horiz);

  float tintMix = clamp(crest * 0.58 + vuBand * 0.34, 0.0, 1.0);
  vec3 tint = mix(u_colorA, u_colorB, tintMix);

  // Adapt cleanly to both dark charcoal and warm light paper grounds.
  vec3 darkCol = u_bg + tint * (energy * u_intensity);
  vec3 lightCol = mix(u_bg, tint, clamp(energy * u_intensity * 0.56, 0.0, 0.38));
  vec3 col = mix(lightCol, darkCol, u_isDark);

  float grain = (hash21(gl_FragCoord.xy + fract(u_time) * 19.0) - 0.5) * 0.016;
  col = clamp(col + grain, 0.0, 1.0);

  gl_FragColor = vec4(col, 1.0);
}
`;

export const FOOTER_VU_SPOTLIGHT_FRAG = `
precision highp float;

varying vec2 v_uv;

uniform vec2 u_resolution;
uniform float u_time;
uniform vec2 u_pointer;
uniform vec3 u_colorA;
uniform vec3 u_colorB;
uniform vec3 u_bg;
uniform float u_intensity;
uniform float u_isDark;
uniform float u_mode;
uniform float u_angle;
uniform float u_pitch;

float hash21(vec2 p) {
  p = fract(p * vec2(233.17, 419.29));
  p += dot(p, p + 29.41);
  return fract(p.x * p.y);
}

void main() {
  vec2 res = max(u_resolution, vec2(1.0));
  vec2 uv = gl_FragCoord.xy / res;
  float aspect = res.x / res.y;
  vec2 centered = (uv - 0.5) * vec2(aspect, 1.0);

  // Scenario mode weights: 0 = normal stream, 1 = late Rec-A guard, 2 = revoked quiet floor.
  float isGuard = 1.0 - smoothstep(0.15, 0.85, abs(u_mode - 1.0));
  float isQuiet = 1.0 - smoothstep(0.15, 0.85, abs(u_mode - 2.0));
  float isNormal = clamp(1.0 - isGuard - isQuiet, 0.0, 1.0);

  float tilt = u_angle + isGuard * 0.06 - isQuiet * 0.08;
  float ca = cos(tilt);
  float sa = sin(tilt);
  vec2 rot = vec2(centered.x * ca - centered.y * sa, centered.x * sa + centered.y * ca);

  // Acoustic harmonic refraction scaled by active scenario.
  float motionScale = isNormal * 1.0 + isGuard * 1.35 + isQuiet * 0.25;
  float wave = sin(rot.y * 3.1 - u_time * 0.36 * motionScale) * 0.032 * motionScale
             + sin(rot.x * 5.4 + u_time * 0.22 * motionScale) * 0.014 * isGuard;

  float slatCoord = (rot.x + wave) * (u_pitch * 1.04);
  float slatIndex = floor(slatCoord);
  float cell = fract(slatCoord);

  float edgeRise = smoothstep(0.0, 0.16, cell);
  float edgeFall = 1.0 - smoothstep(0.24, 0.94, cell);
  float slat = pow(clamp(edgeRise * edgeFall * 1.54, 0.0, 1.0), 1.18);
  float crest = exp(-pow((cell - 0.16) * 13.0, 2.0));

  // Level-meter refraction bar per slat column.
  float colWave = 0.5 + 0.5 * sin(slatIndex * 0.44 - u_time * 0.48 * motionScale);
  float meterHeight = mix(0.16, 0.42, colWave) * mix(1.0, 0.35, isQuiet);
  float meterGlow = exp(-pow((uv.y - 0.54) / max(0.10, meterHeight), 2.0));

  // Guard pulse ring when simulating late Rec-A drop (mode == 1).
  float pulsePos = fract(u_time * 0.09) * 2.2 - 1.1;
  float guardBand = exp(-pow((rot.x - pulsePos) * 3.8, 2.0)) * (0.06 + 0.32 * isGuard);

  // Pointer-tracking studio spotlight clamped comfortably above bottom footer links.
  vec2 spotTarget = vec2(
    clamp(u_pointer.x, 0.22, 0.78),
    clamp(u_pointer.y, 0.46, 0.80)
  );
  vec2 dSpot = (uv - spotTarget) * vec2(aspect * 0.86, 1.06);
  float spot = exp(-dot(dSpot, dSpot) * 2.10);

  vec2 dCenter = (uv - vec2(0.5, 0.56)) * vec2(aspect * 0.70, 1.0);
  float ambient = exp(-dot(dCenter, dCenter) * 1.42) * 0.46;

  // Soften energy behind the bottom link columns for readability.
  float bandGuard = mix(0.24, 1.0, smoothstep(0.08, 0.44, uv.y));
  float lightField = clamp(ambient + spot * 0.92, 0.0, 1.24) * bandGuard;
  float sideFade = 1.0 - smoothstep(0.36, 0.98, abs(uv.x - 0.5) * 1.92);

  float energy = (slat * 0.68 + crest * 0.52 + guardBand * slat) * mix(0.55, 1.0, meterGlow) * lightField * mix(0.28, 1.0, sideFade);
  float highlightMix = clamp(crest * 0.65 + spot * 0.35 + guardBand * 0.4, 0.0, 1.0);
  vec3 tint = mix(u_colorA, u_colorB, highlightMix);

  vec3 darkCol = u_bg + tint * (energy * u_intensity);
  vec3 lightCol = mix(u_bg, tint, clamp(energy * u_intensity * 0.54, 0.0, 0.36));
  vec3 col = mix(lightCol, darkCol, u_isDark);

  float grain = (hash21(gl_FragCoord.xy + fract(u_time) * 23.0) - 0.5) * 0.020;
  col = clamp(col + grain, 0.0, 1.0);

  gl_FragColor = vec4(col, 1.0);
}
`;
