import {SidebarsConfig} from '@docusaurus/plugin-content-docs';

const sidebars: SidebarsConfig = {
  mainSidebar: [
    {
      type: 'category',
      label: 'Getting Started',
      link: {type: 'doc', id: 'getting-started/installation'},
      items: [
        'getting-started/quickstart',
        'getting-started/architecture',
        'getting-started/benchmarking',
        'getting-started/whitepaper',
        'getting-started/releases',
        'getting-started/licensing',
      ],
    },
    {
      type: 'category',
      label: 'User Guide',
      link: {type: 'doc', id: 'user-guide/engine'},
      items: [
        'user-guide/engine',
        {
          type: 'doc',
          id: 'user-guide/duckdb',
          label: 'Native DuckDB Integration',
        },
        {
          type: 'category',
          label: 'Data Sources',
          link: {type: 'doc', id: 'user-guide/data-sources'},
          items: [
            'user-guide/sources/filesystem',
            'user-guide/sources/relational',
            'user-guide/sources/mongo-fhir-server',
            'user-guide/sources/csv',
            'user-guide/sources/existing',
          ],
        },
        {
          type: 'category',
          label: 'Data Extraction',
          items: [
            {
              type: 'doc',
              id: 'user-guide/extraction/fhirpath',
              label: 'FHIRPath',
            },
          ],
        },
        {
          type: 'category',
          label: 'Flattening & Modeling',
          items: ['user-guide/modeling/viewdef', 'user-guide/modeling/omop-mapping', 'user-guide/modeling/ips-summary'],
        },
        {
          type: 'category',
          label: 'Clinical Logic',
          items: [
            'user-guide/analytics/cql',
            {
              type: 'doc',
              id: 'user-guide/analytics/cql-artifacts',
              label: 'CQL Artifacts',
            },
          ],
        },
        {
          type: 'category',
          label: 'Terminology & NLP',
          link: {type: 'doc', id: 'user-guide/terminology/terminology-service'},
          items: [
            'user-guide/terminology/terminology-service',
            'user-guide/terminology/autocoding',
            'user-guide/terminology/notes-pipeline',
          ],
        },
        {
          type: 'category',
          label: 'Identity & Matching',
          items: [
            'user-guide/matching/patient-matching',
            'user-guide/matching/resource-dedup',
          ],
        },
        {
          type: 'category',
          label: 'Quality & Reporting',
          items: [
            'user-guide/quality/dqm',
            'user-guide/quality/piqi',
          ],
        },
        {
          type: 'category',
          label: 'Authoring & Test Tools',
          items: [
            'user-guide/workflows/workload',
            'user-guide/workflows/testgen',
          ],
        },
        {
          type: 'category',
          label: 'Data Tools',
          items: [
            'user-guide/workflows/profile',
            'user-guide/workflows/enrichment',
            'user-guide/workflows/dbt',
          ],
        },
        {
          type: 'category',
          label: 'Interfaces',
          link: {type: 'doc', id: 'user-guide/interfaces/operations'},
          items: [
            'user-guide/interfaces/operations',
            'user-guide/interfaces/cli',
            'user-guide/interfaces/mcp',
          ],
        },
      ],
    },
    {
      type: 'category',
      label: 'Integrations',
      items: [
        {
          type: 'category',
          label: 'HAPI FHIR Server',
          items: [
            'integrations/hapi-postgres',
            'integrations/hapi-fhir',
          ],
        },
        {
          type: 'doc',
          id: 'integrations/mongo-fhir-server',
          label: 'Mongo FHIR Server',
        },
        {
          type: 'doc',
          id: 'integrations/cms-bcda',
          label: 'CMS BCDA',
        },
        {
          type: 'doc',
          id: 'integrations/claims-ingestion',
          label: 'Claims Ingestion',
        },
        {
          type: 'doc',
          id: 'integrations/wasm-engine',
          label: 'WASM Engine',
        },
        {
          type: 'doc',
          id: 'integrations/web-component',
          label: 'Web Components',
        },
      ],
    },
    {
      type: 'category',
      label: 'API Reference',
      link: {type: 'doc', id: 'api-reference/fhir4ds'},
      items: [
        {
          type: 'category',
          label: 'fhir4ds',
          link: {type: 'doc', id: 'api-reference/fhir4ds'},
          collapsed: false,
          items: [
            {
              type: 'doc',
              id: 'api-reference/fhirpath/fhirpath',
              label: 'fhirpath',
            },
            {
              type: 'doc',
              id: 'api-reference/cql/cql',
              label: 'cql',
            },
            {
              type: 'doc',
              id: 'api-reference/viewdef/viewdef',
              label: 'viewdef',
            },
            {
              type: 'doc',
              id: 'api-reference/sqlquery/sqlquery',
              label: 'sqlquery',
            },
            {
              type: 'doc',
              id: 'api-reference/dqm/dqm',
              label: 'dqm',
            },
            {
              type: 'doc',
              id: 'api-reference/matching/matching',
              label: 'matching',
            },
            {
              type: 'doc',
              id: 'api-reference/dedup/dedup',
              label: 'dedup',
            },
            {
              type: 'doc',
              id: 'api-reference/piqi/piqi',
              label: 'piqi',
            },
            {
              type: 'doc',
              id: 'api-reference/workload/workload-api',
              label: 'workload',
            },
            {
              type: 'doc',
              id: 'api-reference/enrichment/enrichment-api',
              label: 'enrichment',
            },
            {
              type: 'doc',
              id: 'api-reference/profile/profile-api',
              label: 'profile',
            },
            {
              type: 'doc',
              id: 'api-reference/testgen/testgen-api',
              label: 'testgen',
            },
            {
              type: 'doc',
              id: 'api-reference/dbt/dbt-api',
              label: 'dbt',
            },
            {
              type: 'doc',
              id: 'api-reference/claims/claims-api',
              label: 'claims',
            },
            {
              type: 'doc',
              id: 'api-reference/devserver/devserver-api',
              label: 'devserver',
            },
            {
              type: 'doc',
              id: 'api-reference/mcp/mcp-api',
              label: 'mcp',
            },
            {
              type: 'category',
              label: 'sources',
              link: {type: 'doc', id: 'api-reference/sources/sources'},
              items: [
                'api-reference/sources/sources-filesystem',
                'api-reference/sources/sources-relational',
                'api-reference/sources/hapi-postgres',
                'api-reference/sources/mongo-fhir-server',
                'api-reference/sources/sources-existing',
                'api-reference/sources/sources-csv',
              ],
            },
          ],
        },
      ],
    },
    {
      type: 'category',
      label: 'Examples',
      items: [
        {
          type: 'doc',
          id: 'examples/dqm-recipes',
          label: 'DQM Production Recipes',
        },
        {
          type: 'doc',
          id: 'examples/cql-playground',
          label: 'CQL Playground',
        },
        {
          type: 'doc',
          id: 'examples/cql-clinic',
          label: 'CQL Clinic',
        },
        {
          type: 'doc',
          id: 'examples/cql-cleanroom',
          label: 'CQL Cleanroom',
        },
        {
          type: 'doc',
          id: 'examples/cms-measures',
          label: 'Quality Measures',
        },
        {
          type: 'doc',
          id: 'examples/viewing-room',
          label: 'Viewing Room',
        },
        {
          type: 'doc',
          id: 'examples/fhir-to-omop',
        },
        {
          type: 'doc',
          id: 'examples/autocoding',
          label: 'NLP',
        },
        {
          type: 'doc',
          id: 'examples/sdc-playground',
          label: 'SDC Forms',
        },
        {
          type: 'doc',
          id: 'examples/smart-demo',
          label: 'SMART on FHIR',
        },
        {
          type: 'doc',
          id: 'examples/bulk-publish',
          label: 'Bulk Publish',
        },
        {
          type: 'doc',
          id: 'examples/notebooks',
          label: 'Notebooks',
        },
        {
          type: 'doc',
          id: 'examples/reference-workflows',
          label: 'Reference workflow tutorials',
        },
      ],
    },
  ],
};

export default sidebars;
