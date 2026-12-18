import { createHash } from 'crypto';
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'fs';
import { join, dirname } from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const fontsDir = join(__dirname, '../static/fonts');

// Create fonts directory if it doesn't exist
if (!existsSync(fontsDir)) {
  mkdirSync(fontsDir, { recursive: true });
}

// sha256 of each file as Google Fonts serves it; a download or a file on disk that differs fails
// the build instead of shipping bytes nobody reviewed.
const fontWeights = {
  300: {
    name: 'Light',
    url: 'https://fonts.gstatic.com/s/poppins/v21/pxiByp8kv8JHgFVrLDz8Z1xlFQ.woff2',
    sha256: '78bc3aa78faec288bbb3bf26c9a0fa4eb67b1e69da94a17233c5cab60525efdb',
  },
  400: {
    name: 'Regular',
    url: 'https://fonts.gstatic.com/s/poppins/v21/pxiEyp8kv8JHgFVrJJfecg.woff2',
    sha256: '7d93459d86585bfcdbb7e0376056226adb25821ee54b96236fe2123e9560929f',
  },
  500: {
    name: 'Medium',
    url: 'https://fonts.gstatic.com/s/poppins/v21/pxiByp8kv8JHgFVrLGT9Z1xlFQ.woff2',
    sha256: 'cd36de204aca2d5fa263a731f7c20009b5e3d754ba1f1e03c33e93a48f3e7446',
  },
  600: {
    name: 'SemiBold',
    url: 'https://fonts.gstatic.com/s/poppins/v21/pxiByp8kv8JHgFVrLEj6Z1xlFQ.woff2',
    sha256: 'f4e80d9dfd374d02989b87a27b5ed4cb78fbb177c27f1478e9a8b0afb7513149',
  },
  700: {
    name: 'Bold',
    url: 'https://fonts.gstatic.com/s/poppins/v21/pxiByp8kv8JHgFVrLCz7Z1xlFQ.woff2',
    sha256: '9338e65fc077355c7a87ae0d64cc101e23b9bf8ad78ae65f0f319c857311b526',
  },
};

// A font already on disk with content is kept (same idea as build-ffmpeg.js isValid), so repeat
// builds and offline builds need no network.
function isValid(path) {
  return existsSync(path) && statSync(path).size > 0;
}

function sha256(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}

class IntegrityError extends Error {}

// Download a file from URL using native fetch (Node.js 18+)
async function downloadFile(url) {
  try {
    const response = await fetch(url);
    if (!response.ok) {
      throw new Error(`Failed to download ${url}: ${response.status} ${response.statusText}`);
    }
    const arrayBuffer = await response.arrayBuffer();
    return Buffer.from(arrayBuffer);
  } catch (error) {
    console.error(`Error downloading ${url}:`, error.message);
    throw error;
  }
}

// Make sure the font file on disk matches its pinned sha256, downloading it when absent or wrong.
// A downloaded file whose sha256 differs raises IntegrityError and is never written.
async function ensureFont(localPath, fontFileName, fontInfo) {
  if (isValid(localPath) && sha256(readFileSync(localPath)) === fontInfo.sha256) {
    console.log(`Skipping ${fontFileName} (already present)`);
    return;
  }
  if (isValid(localPath)) {
    console.log(`${fontFileName} on disk does not match its sha256; downloading it again`);
  }
  console.log(`Downloading ${fontFileName}...`);
  const bytes = await downloadFile(fontInfo.url);
  const actual = sha256(bytes);
  if (actual !== fontInfo.sha256) {
    throw new IntegrityError(`${fontInfo.url}: sha256 ${actual}, expected ${fontInfo.sha256}`);
  }
  writeFileSync(localPath, bytes);
}

// Download all font files
async function downloadFonts() {
  try {
    // Create a CSS file with @font-face rules
    let cssContent = '/* Google Fonts - Poppins */\n';

    // Download each font file directly from Google Fonts
    for (const [weight, fontInfo] of Object.entries(fontWeights)) {
      const fontFileName = `Poppins-${fontInfo.name}.woff2`;
      const localPath = join(fontsDir, fontFileName);

      try {
        await ensureFont(localPath, fontFileName, fontInfo);

        // Add @font-face rule
        cssContent += `\n@font-face {\n`;
        cssContent += `  font-family: 'Poppins';\n`;
        cssContent += `  font-style: normal;\n`;
        cssContent += `  font-weight: ${weight};\n`;
        cssContent += `  font-display: swap;\n`;
        cssContent += `  src: local('Poppins ${fontInfo.name}'), local('Poppins-${fontInfo.name}'), `;
        cssContent += `url('/fonts/${fontFileName}') format('woff2');\n`;
        cssContent += `  unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+2000-206F, U+2074, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;\n`;
        cssContent += `}\n`;

        console.log(`Downloaded ${fontFileName}`);
      } catch (error) {
        // A checksum mismatch is fatal; a network failure (an offline build) skips the font.
        if (error instanceof IntegrityError) throw error;
        console.error(`Error downloading ${fontFileName}:`, error.message);
      }
    }

    // Write the CSS file
    writeFileSync(join(fontsDir, 'poppins.css'), cssContent);
    console.log('Generated poppins.css with @font-face rules');
    console.log('All fonts downloaded successfully!');
  } catch (error) {
    console.error('Error in font download process:', error);
    process.exit(1);
  }
}

// Main function
async function main() {
  await downloadFonts();
}

main();
