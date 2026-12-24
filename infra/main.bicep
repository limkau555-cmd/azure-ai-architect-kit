// Fernhollow Assist: one template, four Azure profiles, and bring-your-own resources.
//
//   free   : free-tier Azure services only (AI Search Free, monitoring). No models in Azure:
//            the API runs on your machine with a local model (Ollama or Foundry Local).
//   payg   : free + Microsoft Foundry models + the API on Container Apps. Default.
//   secure : payg + VNet, private endpoints, public access off on Search and Foundry.
//   full   : payg with production-sized defaults and no small caps (bigger budgets).
//
// Every size, cap and limit is a parameter with a profile default you can override.
// Existing resources (Foundry / Azure OpenAI, AI Search) can be used instead of new ones.
//
// Choose with:  azd env set DEPLOYMENT_PROFILE free|payg|secure|full
// Settings: docs/profiles.md. Costs: docs/costs.md. Decisions: docs/architecture/adr/.

targetScope = 'subscription'

@minLength(1)
@maxLength(40)
@description('Name of the azd environment. Used for the resource group name and resource names.')
param environmentName string

@allowed([
  'eastus'
  'swedencentral'
])
@description('Region. East US and Sweden Central have AI Search semantic ranker and the default models (checked 2026-12-03). East US 2 cannot take new AI Search services right now.')
param location string

@description('Object ID of the person (or CI identity) running azd. Gets data roles so the post-provision hook can build the index.')
param principalId string = ''

@allowed([
  'User'
  'ServicePrincipal'
])
param principalType string = 'User'

@allowed([
  'free'
  'payg'
  'secure'
  'full'
])
@description('Deployment profile. See docs/profiles.md.')
param deploymentProfile string = 'payg'

// ---------------------------------------------------------------------------------------
// Bring your own resources. Leave empty to create new ones.
// ---------------------------------------------------------------------------------------

@description('Existing Foundry / Azure OpenAI endpoint, for example https://<name>.openai.azure.com. No models are deployed when set.')
param existingOpenAiEndpoint string = ''

@description('Optional resource ID of that existing Foundry / Azure OpenAI resource. When set, the template grants your app identity access to it (you need permission to assign roles there).')
param existingAiResourceId string = ''

@description('Existing AI Search endpoint, for example https://<name>.search.windows.net. No search service is created when set.')
param existingSearchEndpoint string = ''

@description('Optional resource ID of that existing search service, so the template can grant roles on it.')
param existingSearchResourceId string = ''

// ---------------------------------------------------------------------------------------
// Models
// ---------------------------------------------------------------------------------------

@description('Chat deployment name. Also the name used with an existing endpoint.')
param chatDeploymentName string = 'chat'

@description('Embedding deployment name. Also the name used with an existing endpoint.')
param embeddingDeploymentName string = 'embedding'

@description('Chat model. gpt-4.1-mini and gpt-4o-mini are deprecated and closed to new subscriptions (2026-12-03).')
param chatModelName string = 'gpt-5.4-mini'

@description('Chat model version. Leave empty to get the default version.')
param chatModelVersion string = ''

@allowed([
  'GlobalStandard'
  'DataZoneStandard'
  'Standard'
  'GlobalProvisionedManaged'
  'DataZoneProvisionedManaged'
  'ProvisionedManaged'
])
@description('Chat deployment type. Provisioned types (PTU) are reserved capacity billed per hour: see docs/costs.md.')
param chatDeploymentType string = 'GlobalStandard'

@description('Chat capacity: thousands of tokens per minute for Standard types, PTUs for Provisioned types.')
param chatCapacity int = 30

param embeddingModelName string = 'text-embedding-3-small'
param embeddingModelVersion string = '1'

@allowed([
  'GlobalStandard'
  'DataZoneStandard'
  'Standard'
])
param embeddingDeploymentType string = 'GlobalStandard'

param embeddingCapacity int = 30

@description('Vector size of the embedding model: 1536 for text-embedding-3-small, 3072 for text-embedding-3-large.')
param embeddingDimensions int = 1536

// ---------------------------------------------------------------------------------------
// Sizes and caps. Empty string or 0 means "use the profile default".
// ---------------------------------------------------------------------------------------

@allowed([
  ''
  'free'
  'basic'
  'standard'
  'standard2'
  'standard3'
])
@description('AI Search tier. Default: free (free, payg), basic (secure, full). Only one Free service per subscription.')
param searchSku string = ''

@description('AI Search replicas. 0 = profile default (1, or 2 in full). 2+ gives a read SLA on Basic and above.')
param searchReplicaCount int = 0

@description('AI Search partitions. 0 = profile default (1).')
param searchPartitionCount int = 0

@description('Container Apps minimum replicas. -1 = profile default (0, or 1 in full).')
param appMinReplicas int = -1

@description('Container Apps maximum replicas. 0 = profile default (2, or 10 in full).')
param appMaxReplicas int = 0

@description('CPU cores per replica, as a string. Empty = profile default (0.5, or 1.0 in full).')
param appCpu string = ''

@description('Memory per replica. Empty = profile default (1Gi, or 2Gi in full).')
param appMemory string = ''

@description('Log Analytics daily cap in GB. 0 = profile default (1, or no cap in full). -1 = no cap.')
param logDailyCapGb int = 0

@description('Deploy a monthly cost budget with alerts. Set to false on subscription types that do not support budgets, or if you manage cost elsewhere.')
param enableBudget bool = true

@description('Monthly budget amount in the billing currency. 0 = profile default (20, 300 in secure, 1000 in full).')
param budgetAmount int = 0

@description('Optional email for budget alerts. Subscription Owners are always notified.')
param alertEmail string = ''

@description('Maximum number of retries for transient model and search responses.')
@minValue(0)
param maxRetries int = 3

@description('Maximum wait in seconds for each retry.')
@minValue(0)
param retryMaxWaitSeconds int = 8

@description('First day of the current month. Do not set this by hand.')
param budgetStartDate string = utcNow('yyyy-MM-01')

@description('Set by azd: true after the first deploy, so a re-provision keeps the current app image.')
param apiExists bool = false

// ---------------------------------------------------------------------------------------
// Derived values
// ---------------------------------------------------------------------------------------

var isFree = deploymentProfile == 'free'
var isSecure = deploymentProfile == 'secure'
var isFull = deploymentProfile == 'full'
var useExistingModels = !empty(existingOpenAiEndpoint)
var useExistingSearch = !empty(existingSearchEndpoint)
var deployModels = !isFree && !useExistingModels
var deploySearch = !useExistingSearch
var deployApp = !isFree

var defaultSearchSku = isSecure || isFull ? 'basic' : 'free'
var requestedSearchSku = empty(searchSku) ? defaultSearchSku : searchSku
var effectiveSearchSku = isSecure && requestedSearchSku == 'free' ? 'basic' : requestedSearchSku
var effectiveReplicas = searchReplicaCount > 0 ? searchReplicaCount : (isFull && effectiveSearchSku != 'free' ? 2 : 1)
var effectivePartitions = searchPartitionCount > 0 ? searchPartitionCount : 1

var publicNetworkAccess = isSecure ? 'Disabled' : 'Enabled'
var token = toLower(uniqueString(subscription().id, environmentName, location))
var searchIndex = 'fernhollow-docs'
var effectiveBudget = budgetAmount > 0 ? budgetAmount : (isFull ? 1000 : (isSecure ? 300 : 20))
var effectiveLogCap = logDailyCapGb != 0 ? logDailyCapGb : (isFull ? -1 : 1)
var tags = {
  'azd-env-name': environmentName
  project: 'azure-ai-architect-kit'
  profile: deploymentProfile
}

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: 'rg-${environmentName}'
  location: location
  tags: tags
}

module monitoring 'modules/monitoring.bicep' = {
  scope: rg
  name: 'monitoring'
  params: {
    location: location
    tags: tags
    token: token
    dailyCapGb: effectiveLogCap
  }
}

module network 'modules/network.bicep' = if (isSecure) {
  scope: rg
  name: 'network'
  params: {
    location: location
    tags: tags
    token: token
  }
}

module search 'modules/search.bicep' = if (deploySearch) {
  scope: rg
  name: 'search'
  params: {
    location: location
    tags: tags
    token: token
    // Never empty here (empty means "profile default" above), but Bicep cannot see that.
    sku: any(effectiveSearchSku)
    replicaCount: effectiveReplicas
    partitionCount: effectivePartitions
    publicNetworkAccess: publicNetworkAccess
  }
}

module foundry 'modules/foundry.bicep' = if (deployModels) {
  scope: rg
  name: 'foundry'
  params: {
    location: location
    tags: tags
    token: token
    publicNetworkAccess: publicNetworkAccess
    chatDeploymentName: chatDeploymentName
    chatModelName: chatModelName
    chatModelVersion: chatModelVersion
    chatDeploymentType: chatDeploymentType
    chatCapacity: chatCapacity
    embeddingDeploymentName: embeddingDeploymentName
    embeddingModelName: embeddingModelName
    embeddingModelVersion: embeddingModelVersion
    embeddingDeploymentType: embeddingDeploymentType
    embeddingCapacity: embeddingCapacity
  }
}

var openAiEndpoint = deployModels ? foundry!.outputs.openAiEndpoint : existingOpenAiEndpoint
var searchEndpoint = deploySearch ? search!.outputs.endpoint : existingSearchEndpoint

module app 'modules/containerapps.bicep' = if (deployApp) {
  scope: rg
  name: 'containerapps'
  params: {
    location: location
    tags: tags
    token: token
    logAnalyticsName: monitoring.outputs.logAnalyticsName
    infrastructureSubnetId: isSecure ? network!.outputs.appsSubnetId : ''
    apiExists: apiExists
    minReplicas: appMinReplicas >= 0 ? appMinReplicas : (isFull ? 1 : 0)
    maxReplicas: appMaxReplicas > 0 ? appMaxReplicas : (isFull ? 10 : 2)
    cpu: empty(appCpu) ? (isFull ? '1.0' : '0.5') : appCpu
    memory: empty(appMemory) ? (isFull ? '2Gi' : '1Gi') : appMemory
    envVars: [
      { name: 'DEPLOYMENT_PROFILE', value: deploymentProfile }
      { name: 'LLM_PROVIDER', value: 'azure' }
      { name: 'SEARCH_PROVIDER', value: 'azure' }
      { name: 'MAX_RETRIES', value: string(maxRetries) }
      { name: 'RETRY_MAX_WAIT_SECONDS', value: string(retryMaxWaitSeconds) }
      { name: 'AZURE_OPENAI_ENDPOINT', value: openAiEndpoint }
      { name: 'AZURE_AI_CHAT_DEPLOYMENT', value: chatDeploymentName }
      { name: 'AZURE_AI_EMBEDDING_DEPLOYMENT', value: embeddingDeploymentName }
      { name: 'EMBEDDING_DIMENSIONS', value: string(embeddingDimensions) }
      { name: 'AZURE_SEARCH_ENDPOINT', value: searchEndpoint }
      { name: 'AZURE_SEARCH_INDEX', value: searchIndex }
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
      // In the secure profile your machine cannot reach Search, so the app builds the index itself.
      { name: 'INGEST_ON_STARTUP', value: isSecure ? 'true' : 'false' }
    ]
  }
}

module privateEndpoints 'modules/private-endpoints.bicep' = if (isSecure) {
  scope: rg
  name: 'private-endpoints'
  params: {
    location: location
    tags: tags
    token: token
    subnetId: network!.outputs.privateEndpointSubnetId
    searchId: deploySearch ? search!.outputs.id : ''
    foundryId: deployModels ? foundry!.outputs.id : ''
    searchZoneId: network!.outputs.searchZoneId
    foundryZoneIds: network!.outputs.foundryZoneIds
  }
}

var appPrincipalId = deployApp ? app!.outputs.identityPrincipalId : ''

module roles 'modules/roles.bicep' = {
  scope: rg
  name: 'roles'
  params: {
    principalId: principalId
    principalType: principalType
    appPrincipalId: appPrincipalId
    appCanWriteIndex: isSecure
    searchName: deploySearch ? search!.outputs.name : ''
    foundryName: deployModels ? foundry!.outputs.name : ''
  }
}

// Roles on existing resources live in another resource group (maybe another subscription).
// This only runs when you give the resource ID, and you need the right to assign roles there.
module existingAiRoles 'modules/existing-roles.bicep' = if (useExistingModels && !empty(existingAiResourceId)) {
  scope: resourceGroup(
    empty(existingAiResourceId) ? subscription().subscriptionId : split(existingAiResourceId, '/')[2],
    empty(existingAiResourceId) ? rg.name : split(existingAiResourceId, '/')[4]
  )
  name: 'existing-ai-roles-${token}'
  params: {
    aiName: empty(existingAiResourceId) ? '' : last(split(existingAiResourceId, '/'))
    searchName: ''
    principalId: principalId
    principalType: principalType
    appPrincipalId: appPrincipalId
    appCanWriteIndex: false
  }
}

module existingSearchRoles 'modules/existing-roles.bicep' = if (useExistingSearch && !empty(existingSearchResourceId)) {
  scope: resourceGroup(
    empty(existingSearchResourceId) ? subscription().subscriptionId : split(existingSearchResourceId, '/')[2],
    empty(existingSearchResourceId) ? rg.name : split(existingSearchResourceId, '/')[4]
  )
  name: 'existing-search-roles-${token}'
  params: {
    aiName: ''
    searchName: empty(existingSearchResourceId) ? '' : last(split(existingSearchResourceId, '/'))
    principalId: principalId
    principalType: principalType
    appPrincipalId: appPrincipalId
    appCanWriteIndex: isSecure
  }
}

module budget 'modules/budget.bicep' = if (enableBudget) {
  scope: rg
  name: 'budget'
  params: {
    name: 'budget-${environmentName}'
    amount: effectiveBudget
    startDate: budgetStartDate
    alertEmail: alertEmail
  }
}

// Outputs become azd environment values (.azure/<env>/.env), used by hooks and local runs.
output AZURE_RESOURCE_GROUP string = rg.name
output DEPLOYMENT_PROFILE string = deploymentProfile
output AZURE_SEARCH_ENDPOINT string = searchEndpoint
output AZURE_SEARCH_INDEX string = searchIndex
output AZURE_SEARCH_SKU string = deploySearch ? effectiveSearchSku : 'existing'
output AZURE_OPENAI_ENDPOINT string = openAiEndpoint
output AZURE_AI_PROJECT_ENDPOINT string = deployModels ? foundry!.outputs.projectEndpoint : ''
output AZURE_AI_CHAT_DEPLOYMENT string = chatDeploymentName
output AZURE_AI_EMBEDDING_DEPLOYMENT string = embeddingDeploymentName
output EMBEDDING_DIMENSIONS string = string(embeddingDimensions)
output APPLICATIONINSIGHTS_CONNECTION_STRING string = monitoring.outputs.appInsightsConnectionString
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = deployApp ? app!.outputs.registryLoginServer : ''
output SERVICE_API_NAME string = deployApp ? app!.outputs.name : ''
output SERVICE_API_URI string = deployApp ? app!.outputs.uri : ''
output SERVICE_API_IDENTITY_PRINCIPAL_ID string = appPrincipalId
output BUDGET_AMOUNT_EFFECTIVE int = enableBudget ? effectiveBudget : 0
