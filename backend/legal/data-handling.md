# Data Handling & Security Policy

**Last Updated: May 2026**

## 1. Introduction

Lifespan.live ("Lifespan," "we," "our," or "us") processes sensitive health data. This Data Handling & Security Policy describes our practices for data protection, retention, and security. This policy supplements our Privacy Policy and is incorporated into our Terms of Service.

## 2. Data Classification

We classify all data processed by the Service into the following categories:

| Classification | Description | Examples |
|---------------|-------------|----------|
| **PHI/Sensitive** | Personal health information and data that could identify an individual's health status | Lab results, diagnoses, medications, supplement regimens, wearable biometric data, medical imaging, GP notes |
| **Personal** | Information that identifies an individual but is not health-related | Email address, name, profile picture |
| **Operational** | Data required for the Service to function | Account IDs, authentication tokens, preference settings |
| **Anonymized** | Data that cannot be linked to an identifiable individual | Aggregated usage statistics, de-identified trend data |

## 3. Data Encryption

### 3.1 Encryption at Rest
| Data Store | Encryption Method |
|------------|-------------------|
| Database (PostgreSQL) | AES-256 full-disk encryption; column-level encryption for access tokens, refresh tokens, and PHI fields |
| File Storage (S3-compatible / local) | AES-256 server-side encryption |
| Backups | AES-256 encrypted before storage |

### 3.2 Encryption in Transit
| Path | Protocol |
|------|----------|
| Client to Server | TLS 1.3 (HTTPS only; HSTS enforced) |
| Server to Database | TLS 1.3 |
| Server to AI Providers (Gemini, DeepSeek) | TLS 1.3 |
| Server to Third-Party APIs (Google, Fitbit, Oura, Withings) | TLS 1.3 |

### 3.3 Key Management
Encryption keys are managed through our cloud provider's Key Management Service (KMS). Keys are rotated on a regular schedule. Access to keys is restricted to authorized personnel and logged for audit purposes.

## 4. Access Control

### 4.1 Authentication
All access to the Service requires authentication via JWT-based OAuth2 with access and refresh tokens. Access tokens are short-lived (1 hour). Refresh tokens are rotated on use.

### 4.2 Authorization
Users can only access their own data. All API endpoints validate user identity and authorization before returning data. Row-level security is enforced at the application layer — every database query includes a user ID filter.

### 4.3 Administrative Access
Administrative access to production infrastructure is restricted to authorized personnel, requires multi-factor authentication, and is logged and audited. No administrator can access unencrypted user health data through administrative interfaces.

### 4.4 Third-Party Access
We do not sell, rent, or share your health data with third parties. When we use AI service providers (Google Gemini, DeepSeek), we send only the minimum data necessary for the specific request — a single document, a query, or an anonymized extract — never your complete health record. Data sent to AI providers is subject to their data processing terms and is not used to train their models.

## 5. AI Data Processing

Our AI processing pipeline follows these principles:

| Principle | Implementation |
|-----------|---------------|
| **Data Minimization** | Only the specific document, metric, or query relevant to the current request is sent to the AI provider |
| **No Training** | We use enterprise/API-tier AI services that do not use customer data for model training |
| **Stateless Processing** | AI processing is stateless — your data is not retained by the AI provider after the response is returned |
| **Caching** | LLM results are cached locally to minimize repeated data transmission. Cache entries are stored in our database, not with the AI provider |

## 6. Data Storage and Infrastructure

### 6.1 Infrastructure
The Service is hosted on cloud infrastructure with SOC 2 Type II certification. Physical security of data centers is managed by our cloud provider.

### 6.2 Database
We use PostgreSQL with the following protections:
- Connection pooling with TLS
- Prepared statements to prevent SQL injection
- Regular backups (daily full, continuous WAL archiving)
- Point-in-time recovery capability

### 6.3 File Storage
Uploaded documents, images, and processed files are stored in S3-compatible storage with:
- Private buckets (no public access)
- Pre-signed URLs for temporary access (never exposed publicly)
- Server-side encryption

## 7. Data Retention and Deletion

### 7.1 Active Retention
User data is retained indefinitely while the account is active to provide longitudinal health tracking.

### 7.2 Account Deletion
When you delete your account:
1. All personal and health data is marked for deletion immediately
2. Database records are permanently removed within 30 days
3. Stored files are permanently deleted within 30 days
4. Encrypted backups containing your data cycle out within 90 days
5. Anonymized, aggregated data that cannot identify you may be retained

### 7.3 Third-Party Disconnection
When you disconnect a third-party integration (Gmail, Drive, Fitbit, Oura, Withings):
1. We revoke our access token with the third party where supported
2. Previously imported data remains in your account (you may delete it manually)
3. We stop importing new data from that integration

### 7.4 Legal Holds
In certain circumstances, we may be required to retain data beyond the normal retention period due to legal obligations, ongoing litigation, or regulatory requirements.

## 8. Breach Detection and Response

### 8.1 Monitoring
We maintain continuous monitoring of our infrastructure for security events, including:
- Unauthorized access attempts
- Anomalous data access patterns
- System and application vulnerabilities

### 8.2 Breach Notification
In the event of a data breach involving your personal or health information, we will:
1. Investigate and contain the breach within 24 hours of discovery
2. Notify affected users within 72 hours of confirming the breach
3. Notify relevant regulatory authorities as required by applicable law
4. Provide a description of the breach, the data affected, and the steps we are taking to mitigate harm

## 9. Secure Development

### 9.1 Development Practices
- All code changes undergo review before deployment
- Security-sensitive changes receive additional review
- Dependencies are regularly scanned for known vulnerabilities
- Input validation and output encoding are applied at all system boundaries

### 9.2 Testing
- Automated tests run on every change
- Security-focused test cases cover authentication, authorization, input validation, and data isolation
- Regular penetration testing is conducted by qualified security researchers

## 10. Your Responsibilities

As a user of Lifespan, you share responsibility for the security of your data:
- Use a strong, unique password for your account
- Do not share your login credentials
- Log out from shared or public devices
- Keep your browser and operating system up to date
- Review your connected integrations periodically and disconnect any you no longer use
- Be aware of the data you upload and share through the Service

## 11. Compliance Framework

Our security program is designed to align with the following frameworks and standards:
- HIPAA Security Rule (administrative, physical, and technical safeguards)
- GDPR data protection principles
- NIST Cybersecurity Framework
- OWASP Application Security Verification Standard

## 12. Contact

For security questions, vulnerability reports, or to exercise your data rights:

- **Email**: security@lifespan.live
- **Privacy inquiries**: privacy@lifespan.live
- **Responsible Disclosure**: We welcome reports of security vulnerabilities. Please email security@lifespan.live with details. We commit to acknowledging reports within 48 hours and providing a timeline for resolution.
