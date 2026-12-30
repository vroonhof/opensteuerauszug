from typing import Dict, Any, Union, Literal, Optional
from pydantic import BaseModel, Field, ConfigDict
from decimal import Decimal

from opensteuerauszug.render.translations import DEFAULT_LANGUAGE


class GeneralSettings(BaseModel):
    '''General settings applicable globally.'''

    canton: Optional[str] = Field(
        default=None,
        description="Your canton (e.g., 'ZH', 'BE'). If not provided, will be extracted from importer data (e.g., IBKR flex report).",
    )
    full_name: str = Field(description="Your full name for tax documents.")
    language: str = Field(
        default=DEFAULT_LANGUAGE,
        description="Default language for documents (e.g., 'de', 'fr', 'it').",
    )
    processing_flags: Dict[str, bool] = Field(
        default_factory=dict, description="Default processing flags."
    )
    minimal_uses_placeholder_frontpage: bool = Field(
        default=True,
        description=(
            "If True, a minimal tax statement replaces the summary on the first "
            "page with a placeholder notice and different info texts."
        ),
    )
    experimental_importers: bool = Field(
        default=False, description="If True, experimental importers (like Fidelity) are enabled."
    )

    model_config = ConfigDict(extra="allow")


class BrokerSettings(GeneralSettings):
    '''Settings specific to a financial institution (broker), inheriting from GeneralSettings.'''

    # Broker-specific fields can be added here if any arise beyond what GeneralSettings provides.
    # For now, it mostly serves as a hierarchical level.
    pass


class AccountSettingsBase(BrokerSettings):
    '''Base model for account-specific settings, inheriting from BrokerSettings.'''

    account_number: str = Field(
        description="The actual account number (e.g., IBAN or bank-specific format). This is mandatory at the account level."
    )

    # Contextual information to be added by the ConfigManager
    broker_name: str = Field(description="Name of the broker/financial institution.")
    account_name_alias: str = Field(
        description="User-defined alias for the account from the config file."
    )


class SchwabAccountSettings(AccountSettingsBase):
    '''Specific configuration settings for a Schwab account.'''

    # Add any Schwab-specific fields here if needed in the future.
    # For example:
    # schwab_specific_option: bool = True
    pass


class IbkrAccountSettings(AccountSettingsBase):
    """
    Settings for a single Interactive Brokers account.
    """

    ignore_rights_issues: bool = Field(
        default=False,
        description="If True, omit rights issues from the statement when both start and end position balances are zero.",
    )
    # name: Optional[str] = Field(default=None, description="A user-defined name for this account (e.g., 'My IBKR Trading Account').")
    # account_id: Optional[str] = Field(default=None, description="The Interactive Brokers account ID (e.g., U1234567). Optional, as this is usually in the Flex statement, but can be used for validation or selection if a statement contains multiple accounts.")
    # Add any other IBKR-specific settings here if needed in the future,
    # for example, default currency assumptions if not always clear from the report,
    # or specific reconciliation strategies.
    # strict_validation: bool = Field(default=True, description="If True, perform stricter validation of statement data against settings (e.g., matching account_id).")

    # Note: This inherits account_number from AccountSettingsBase, which is good.
    # IBKR's account_id (e.g. U1234567) should typically be mapped to account_number.
    # The separate 'account_id' field here can be kept for clarity or future use if needed,
    # but for consistency with AccountSettingsBase, the primary IBKR account ID should populate 'account_number'.
    # Consider a validator or pre-processing step if 'account_id' is provided and 'account_number' is not,
    # to automatically populate 'account_number' from 'account_id'.
    # For now, we assume 'account_number' will be correctly set to the IBKR account ID.


# Add other broker-specific account settings here if needed, e.g.:
# class UBSAccountSettings(AccountSettingsBase):
#     ubs_specific_feature_enabled: bool = False


class FidelityAccountSettings(AccountSettingsBase):
    '''Specific configuration settings for a Fidelity account.'''

    # Add any Fidelity-specific fields here if needed in the future.
    # For example:
    # Fidelity_specific_option: bool = True
    pass


class DegiroAccountSettings(AccountSettingsBase):
    '''Specific configuration settings for a Degiro account.'''

    pass


class MssbAccountSettings(AccountSettingsBase):
    '''Specific configuration settings for a Morgan Stanley (MSSB) account.'''

    pass


class YuhAccountSettings(AccountSettingsBase):
    '''Specific configuration settings for a Yuh account.'''

    closing_balances: Dict[str, Decimal] = Field(
        default_factory=dict,
        description=(
            "Optional explicit year-end cash balances by currency to override "
            "activity-reconstructed balances."
        ),
    )


class CalculateSettings(BaseModel):
    """Settings for the calculation process."""

    keep_existing_payments: bool = Field(
        default=False, description="If True, keep existing payments when calculating tax values."
    )
    allow_above_treaty_withholding: bool = Field(
        default=False, description="Allow broker withholding > KL calculation"
    )
    tolerance: Decimal = Field(
        default=Decimal('0.05'),
        description="Tolerance (in CHF) for " "PaymentReconciliationCalculator",
    )


# A type union for all possible specific account settings models
SpecificAccountSettingsUnion = Union[
    SchwabAccountSettings,
    IbkrAccountSettings,
    FidelityAccountSettings,
    DegiroAccountSettings,
    MssbAccountSettings,
    YuhAccountSettings,
]


class ConcreteAccountSettings(BaseModel):
    '''
    A wrapper model that holds the actual specific account settings.
    This is what the ConfigManager.get_account_settings will return.
    The 'settings' field will contain an instance of SchwabAccountSettings,
    or other specific types in the future.
    '''

    kind: Literal["schwab", "ibkr", "fidelity", "degiro", "mssb", "yuh"]
    settings: SpecificAccountSettingsUnion

    # Delegate attribute access to the underlying specific settings model
    # This allows direct access like: config.account_number
    def __getattr__(self, name: str) -> Any:
        if hasattr(self.settings, name):
            return getattr(self.settings, name)
        # Raise AttributeError if not found in self.settings or self itself
        # Check self explicitly to avoid recursion if 'settings' is not yet initialized
        if name in self.__dict__ or (hasattr(self, 'settings') and name in self.settings.__dict__):
            return super().__getattribute__(name)  # Fallback to default behavior
        raise AttributeError(
            f"'{self.__class__.__name__}' object and its underlying '{self.settings.__class__.__name__}' settings have no attribute '{name}'"
        )


# Example of how it might be used by ConfigManager:
# resolved_data = {"canton": "ZH", ..., "broker_name": "schwab", ...}
# schwab_settings = SchwabAccountSettings(**resolved_data)
# concrete_settings = ConcreteAccountSettings(kind="schwab", settings=schwab_settings)


# Ensure this model is added to the ImporterSettings union type if that's how specific settings are handled.
# For now, assuming it will be directly used by the CLI or main application.
