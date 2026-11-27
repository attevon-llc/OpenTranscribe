import type {SidebarsConfig} from '@docusaurus/plugin-content-docs';

// This runs in Node.js - Don't use client-side code here (browser APIs, JSX...)

/**
 * Creating a sidebar enables you to:
 - create an ordered group of docs
 - render a sidebar for each doc of that group
 - provide next/previous navigation

 The sidebars can be generated from the filesystem, or explicitly defined here.

 Create as many sidebars as you want.
 */
const sidebars: SidebarsConfig = {
  // Main documentation sidebar
  docsSidebar: [
    {
      type: 'category',
      label: 'Getting Started',
      items: [
        'getting-started/introduction',
        'getting-started/quick-start',
        'getting-started/first-transcription',
        'getting-started/screenshots',
      ],
    },
    {
      type: 'category',
      label: 'Installation',
      items: [
        'installation/docker-compose',
        'installation/deployment-variants',
        'installation/small-business-lan',
        'installation/hardware-requirements',
        'installation/gpu-setup',
        'installation/huggingface-setup',
        'installation/offline-installation',
        'installation/troubleshooting',
      ],
    },
    {
      type: 'category',
      label: 'User Guide',
      items: [
        'user-guide/uploading-files',
        'user-guide/watch-sources',
        'user-guide/speaker-management',
        'user-guide/ai-summarization',
        'user-guide/search-and-filters',
        'user-guide/chatting-with-transcripts',
        'user-guide/without-an-ai-model',
        'user-guide/collections',
        'user-guide/tags',
        'user-guide/trash-and-hidden-files',
        'user-guide/legal-holds',
        'user-guide/notifications-and-about',
        'user-guide/admin-panel',
        'user-guide/erase-my-account',
      ],
    },
    {
      type: 'category',
      label: 'Features',
      items: [
        'features/transcription',
        'features/local-transcription-models',
        'features/speaker-diarization',
        'features/boundary-correction',
        'features/content-redaction',
        'features/privacy-controls',
        'features/document-export',
        'features/watch-sources',
        'features/llm-integration',
        'features/rag-chat',
        'features/usage-tracking',
        'features/authentication',
        'features/pipeline-optimization',
      ],
    },
    {
      type: 'category',
      label: 'Authentication',
      items: [
        'authentication/overview',
        'authentication/ldap',
        'authentication/oidc',
        'authentication/saml',
        'authentication/pki',
        'authentication/proxy',
        'authentication/groups',
        'authentication/email-delivery',
      ],
    },
    {
      type: 'category',
      label: 'Configuration',
      items: [
        'configuration/environment-variables',
        'configuration/multi-gpu-scaling',
        'configuration/nginx-setup',
        'configuration/neural-search-setup',
        'configuration/embedding-migration',
        'configuration/password-policy',
        'configuration/legal-processing-gate',
      ],
    },
    {
      type: 'category',
      label: 'Operations',
      items: [
        'operations/production-deployment',
        'operations/deployment-configuration',
        'operations/fresh-deployments',
        'operations/backup-restore',
        'operations/object-storage',
        'operations/storage-recovery',
        'operations/backup-audit',
        'operations/upgrading',
        'operations/upgrading-to-0-6-0',
        'operations/upgrading-to-0-6-1',
        'operations/upgrading-to-0-7-0',
        'operations/monitoring',
        'operations/performance-tuning',
        'operations/scaling-and-sizing',
        'operations/prompt-engineering',
        'operations/security-hardening',
        'operations/verify-images',
        'operations/audit-integrity',
        'operations/support-access',
        'operations/gdpr-erasure',
        'operations/telemetry',
        'operations/public-demo',
        'legal/legal-documents',
        'legal/third-party-licenses',
        'operations/runbooks',
      ],
    },
    {
      type: 'category',
      label: 'Developer Guide',
      items: [
        'developer-guide/roadmap',
        'developer-guide/architecture',
        'developer-guide/diarization-boundary-correction',
        'developer-guide/watch-sources',
        'developer-guide/rag-chat',
        'developer-guide/rag-evaluation',
        'developer-guide/rag-design-and-validation',
        'developer-guide/rag-prior-art-and-packages',
        'developer-guide/contributing',
        'developer-guide/testing',
        'developer-guide/full-test-matrix',
        'developer-guide/performance-testing',
        'developer-guide/releasing',
        'developer-guide/object-store-decision',
        'developer-guide/ffmpeg-wasm-build',
      ],
    },
    'faq',
  ],

  // API Reference sidebar - commented out until pages are created
  // apiSidebar: [
  //   {
  //     type: 'category',
  //     label: 'API Reference',
  //     items: [
  //       'api/authentication',
  //       'api/files',
  //       'api/transcriptions',
  //       'api/speakers',
  //       'api/summaries',
  //       'api/search',
  //       'api/websockets',
  //     ],
  //   },
  // ],
};

export default sidebars;
