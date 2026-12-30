import os
import pytest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import List
import tempfile

from opensteuerauszug.core.position_reconciler import PositionReconciler
from opensteuerauszug.importers.ibkr.ibkr_importer import (
    IbkrImporter,
    is_summary_level,
    should_skip_pseudo_account_entry,
)
from opensteuerauszug.config.models import IbkrAccountSettings
from opensteuerauszug.model.ech0196 import (
    Client,
)

# Check if ibflex is available, skip tests if not
try:
    from ibflex import parser as ibflex_parser

    IBFLEX_INSTALLED = True
except ImportError:
    IBFLEX_INSTALLED = False

pytestmark = pytest.mark.skipif(
    not IBFLEX_INSTALLED, reason="ibflex library is not installed, skipping IBKR importer tests"
)


class DummyIbkrEntry:
    def __init__(self, account_id=None, level_of_detail=None):
        self.accountId = account_id
        self.levelOfDetail = level_of_detail


def test_invariant_summary_level_detected_case_insensitively():
    assert is_summary_level(DummyIbkrEntry(level_of_detail="summary"))


def test_invariant_non_summary_level_not_detected():
    assert not is_summary_level(DummyIbkrEntry(level_of_detail="DETAIL"))


def test_invariant_hyphen_account_entry_is_skipped():
    assert should_skip_pseudo_account_entry(
        DummyIbkrEntry(account_id="-", level_of_detail="DETAIL")
    )


def test_invariant_missing_account_summary_entry_is_skipped():
    assert should_skip_pseudo_account_entry(
        DummyIbkrEntry(account_id=None, level_of_detail="SUMMARY")
    )


def test_invariant_missing_account_detail_entry_is_not_skipped():
    assert not should_skip_pseudo_account_entry(
        DummyIbkrEntry(account_id=None, level_of_detail="DETAIL")
    )


# Define a basic sample IBKR Flex Query XML as a string
SAMPLE_IBKR_FLEX_XML_VALID = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <Trade transactionID="1001" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" issuerCountryCode="US" currency="USD" quantity="10" tradeDate="2023-03-15" settleDateTarget="2023-03-17" tradePrice="280.00" tradeMoney="2800.00" buySell="BUY" ibCommission="-1.00" ibCommissionCurrency="USD" netCash="-2801.00" />
        <Trade transactionID="1002" accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" issuerCountryCode="IE" currency="USD" quantity="-5" tradeDate="2023-06-20" settleDateTarget="2023-06-22" tradePrice="180.00" tradeMoney="-900.00" buySell="SELL" ibCommission="-0.50" ibCommissionCurrency="USD" netCash="899.50" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" issuerCountryCode="US" currency="USD" position="10" markPrice="300.00" positionValue="3000.00" reportDate="2023-12-31" />
      </OpenPositions>
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Deposits/Withdrawals" currency="USD" amount="5000.00" description="Initial Deposit" conid="" symbol="" dateTime="2023-01-10T09:00:00" assetCategory="" />
        <CashTransaction accountId="U1234567" type="Broker Interest Received" currency="USD" amount="25.50" description="Interest on Cash" conid="" symbol="" dateTime="2023-08-15T00:00:00" assetCategory="" />
        <CashTransaction accountId="U1234567" type="Dividends" currency="USD" amount="50.00" description="MSFT Dividend" conid="272120" symbol="MSFT" dateTime="2023-09-05T00:00:00" assetCategory="STK" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="3148.50" fromDate="2023-01-01" toDate="2023-12-31" />
        <CashReportCurrency accountId="U1234567" currency="EUR" startingCash="0" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_AGGREGATE = """
<FlexQueryResponse queryName="AggQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <Trade transactionID="1101" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" quantity="5" tradeDate="2023-03-15" settleDateTarget="2023-03-17" tradePrice="280.00" tradeMoney="1400.00" buySell="BUY" ibCommission="-0.50" netCash="-1400.50" ibOrderID="123456788" />
        <Trade transactionID="1102" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" quantity="5" tradeDate="2023-03-15" settleDateTarget="2023-03-17" tradePrice="281.00" tradeMoney="1405.00" buySell="BUY" ibCommission="-0.50" netCash="-1405.50" ibOrderID="123456788" />
        <Trade transactionID="1105" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" quantity="10" tradeDate="2023-03-15" settleDateTarget="2023-03-17" tradePrice="282.00" tradeMoney="2820.00" buySell="BUY" ibCommission="-0.50" netCash="-2820.50" ibOrderID="123456789" />
        <Trade transactionID="1103" accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" currency="USD" quantity="-2" tradeDate="2023-06-20" settleDateTarget="2023-06-22" tradePrice="180.00" tradeMoney="-360.00" buySell="SELL" ibCommission="-0.20" netCash="359.80" />
        <Trade transactionID="1104" accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" currency="USD" quantity="-3" tradeDate="2023-06-20" settleDateTarget="2023-06-22" tradePrice="179.50" tradeMoney="-538.50" buySell="SELL" ibCommission="-0.30" netCash="538.20" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" position="20" markPrice="300.00" positionValue="6000.00" reportDate="2023-12-31" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_MISSING_FIELD = """
<FlexQueryResponse queryName="TestQueryMissing" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U7654321" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <!-- Missing tradeDate -->
        <Trade transactionID="2001" accountId="U7654321" assetCategory="STK" symbol="GOOG" description="ALPHABET INC" conid="20881" currency="USD" quantity="5" settleDateTarget="2023-04-03" tradePrice="100.00" tradeMoney="500.00" buySell="BUY" ibCommission="-0.70" ibCommissionCurrency="USD" netCash="-500.70" />
      </Trades>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_INTEREST_WITH_SECURITY = """
<FlexQueryResponse queryName="InterestSecurity" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Broker Interest Paid" currency="USD" amount="5.00" description="Interest on MSFT" conid="272120" symbol="MSFT" dateTime="2023-01-05T00:00:00" assetCategory="STK" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="5.00" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_TRANSFER = """
<FlexQueryResponse queryName="TransferQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Transfers>
        <Transfer accountId="U1234567" type="INTERNAL" direction="IN" assetCategory="STK" symbol="GME" description="GAMESTOP" conid="123456" isin="US36467W1099" currency="USD" quantity="10" date="2023-07-01" account="Other Account" />
        <Transfer accountId="U1234567" type="INTERNAL" direction="IN" assetCategory="CASH" currency="USD" cashTransfer="100" date="2023-07-01" account="Other Account" />
      </Transfers>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# Flex query with both "Transfer" and "Lot" options selected: the Transfer is
# repeated as TransferLot entries which must not be double counted (issue #440).
SAMPLE_IBKR_FLEX_XML_TRANSFER_WITH_LOTS = """
<FlexQueryResponse queryName="TransferLotQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Transfers>
        <Transfer accountId="U1234567" type="FOP" direction="IN" assetCategory="STK" symbol="GOOG" description="ALPHABET INC-CL C" conid="208813720" isin="US02079K1079" currency="USD" quantity="84" date="20251104" account="Other Account" />
        <TransferLot accountId="U1234567" type="FOP" direction="IN" assetCategory="STK" symbol="GOOG" description="ALPHABET INC-CL C" conid="208813720" isin="US02079K1079" currency="USD" quantity="52.412" date="20251104" account="Other Account" />
        <TransferLot accountId="U1234567" type="FOP" direction="IN" assetCategory="STK" symbol="GOOG" description="ALPHABET INC-CL C" conid="208813720" isin="US02079K1079" currency="USD" quantity="31.588" date="20251104" account="Other Account" />
      </Transfers>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="GOOG" description="ALPHABET INC-CL C" conid="208813720" isin="US02079K1079" currency="USD" position="84" markPrice="100" positionValue="8400" reportDate="20251231" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_TRANSFER_WRONG_SIGN = """
<FlexQueryResponse queryName="TransferQueryWrong" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Transfers>
        <Transfer accountId="U1234567" type="INTERNAL" direction="OUT" assetCategory="STK" symbol="GME" description="GAMESTOP" conid="123456" isin="US36467W1099" currency="USD" quantity="10" date="2023-07-01" account="Other Account" />
      </Transfers>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# Cancelled OUT transfer (code="Ca") with positive quantity, plus the original and a later successful transfer
SAMPLE_IBKR_FLEX_XML_TRANSFER_CANCELLED_OUT = """
<FlexQueryResponse queryName="TransferCancelledQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Transfers>
        <Transfer accountId="U1234567" acctAlias="" model="" currency="USD" fxRateToBase="0.83785" assetCategory="STK" subCategory="ETF" symbol="VWO" description="VANGUARD FTSE EMERGING MARKE" conid="11111111" securityID="US9220428588" securityIDType="ISIN" cusip="922042858" isin="US9220428588" figi="BBG000HT88C8" listingExchange="ARCA" underlyingConid="" underlyingSymbol="VWO" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" reportDate="20250516" date="20250512" dateTime="20250512" settleDate="20250516" type="FOP" direction="OUT" company="--" account="222222" accountName="" deliveringBroker="0908" quantity="58" transferPrice="0" positionAmount="2682.5" positionAmountInBase="2247.532625" pnlAmount="0" pnlAmountInBase="0" cashTransfer="0" code="Ca" clientReference="" transactionID="32922449542" levelOfDetail="TRANSFER" positionInstructionID="" positionInstructionSetID="" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
        <Transfer accountId="U1234567" acctAlias="" model="" currency="USD" fxRateToBase="0.8358" assetCategory="STK" subCategory="ETF" symbol="VWO" description="VANGUARD FTSE EMERGING MARKE" conid="11111111" securityID="US9220428588" securityIDType="ISIN" cusip="922042858" isin="US9220428588" figi="BBG000HT88C8" listingExchange="ARCA" underlyingConid="" underlyingSymbol="VWO" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" reportDate="20250515" date="20250512" dateTime="20250512" settleDate="20250516" type="FOP" direction="OUT" company="--" account="222222" accountName="" deliveringBroker="0908" quantity="-58" transferPrice="0" positionAmount="-2682.5" positionAmountInBase="-2242.0335" pnlAmount="0" pnlAmountInBase="0" cashTransfer="0" code="" clientReference="" transactionID="32898112287" levelOfDetail="TRANSFER" positionInstructionID="" positionInstructionSetID="" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
        <Transfer accountId="U1234567" acctAlias="" model="" currency="USD" fxRateToBase="0.83785" assetCategory="STK" subCategory="ETF" symbol="VWO" description="VANGUARD FTSE EMERGING MARKE" conid="11111111" securityID="US9220428588" securityIDType="ISIN" cusip="922042858" isin="US9220428588" figi="BBG000HT88C8" listingExchange="ARCA" underlyingConid="" underlyingSymbol="VWO" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" reportDate="20250516" date="20250516" dateTime="20250516" settleDate="20250516" type="FOP" direction="OUT" company="--" account="222222" accountName="" deliveringBroker="0908" quantity="-58" transferPrice="0" positionAmount="-2765.44" positionAmountInBase="-2317.023904" pnlAmount="0" pnlAmountInBase="0" cashTransfer="0" code="" clientReference="" transactionID="32922449578" levelOfDetail="TRANSFER" positionInstructionID="" positionInstructionSetID="" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </Transfers>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# Inbound position transfer with no other transactions - just Transfer + OpenPosition
SAMPLE_IBKR_FLEX_XML_TRANSFER_ONLY_WITH_OPEN_POSITION = """
<FlexQueryResponse queryName="TransferOnlyQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <OpenPositions>
        <OpenPosition accountId="U1234567" acctAlias="" model="" currency="EUR" fxRateToBase="0.93109" assetCategory="STK" subCategory="ETF" symbol="IWDA" description="ISHARES CORE MSCI WORLD" conid="12345678" securityID="IE00B4L5Y983" securityIDType="ISIN" cusip="" isin="IE00B4L5Y983" figi="BBG000P71QK5" listingExchange="AEB" underlyingConid="" underlyingSymbol="IWDA" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="IE" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" reportDate="2025-12-31" position="13" markPrice="111.53" positionValue="1449.89" openPrice="58.33" costBasisPrice="58.33" costBasisMoney="758.19" percentOfNAV="3.49" fifoPnlUnrealized="691.7" side="Long" levelOfDetail="SUMMARY" openDateTime="" holdingPeriodDateTime="" vestingDate="" code="" originatingOrderID="" originatingTransactionID="" accruedInt="" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </OpenPositions>
      <Transfers>
        <Transfer accountId="U1234567" acctAlias="" model="" currency="EUR" fxRateToBase="0.944" assetCategory="STK" subCategory="ETF" symbol="IWDA" description="ISHARES CORE MSCI WORLD" conid="12345678" securityID="IE00B4L5Y983" securityIDType="ISIN" cusip="" isin="IE00B4L5Y983" figi="BBG000P71QK5" listingExchange="AEB" underlyingConid="" underlyingSymbol="IWDA" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="IE" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" reportDate="2025-08-13" date="2025-08-13" dateTime="2025-08-13" settleDate="2025-08-15" type="FOP" direction="IN" company="--" account="ExternalAccount" accountName="" deliveringBroker="Multiple" quantity="13" transferPrice="0" positionAmount="1354.02" positionAmountInBase="1278.19488" pnlAmount="0" pnlAmountInBase="0" cashTransfer="0" code="" clientReference="" transactionID="TX123456" levelOfDetail="TRANSFER" positionInstructionID="" positionInstructionSetID="" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </Transfers>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="EUR" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# OpenPosition only with no mutations at all (no trades, transfers, corporate actions)
SAMPLE_IBKR_FLEX_XML_OPEN_POSITION_ONLY = """
<FlexQueryResponse queryName="OpenPositionOnlyQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <OpenPositions>
        <OpenPosition accountId="U1234567" acctAlias="" model="" currency="EUR" fxRateToBase="0.93109" assetCategory="STK" subCategory="ETF" symbol="IWDA" description="ISHARES CORE MSCI WORLD" conid="12345678" securityID="IE00B4L5Y983" securityIDType="ISIN" cusip="" isin="IE00B4L5Y983" figi="BBG000P71QK5" listingExchange="AEB" underlyingConid="" underlyingSymbol="IWDA" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="IE" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" reportDate="2025-12-31" position="13" markPrice="111.53" positionValue="1449.89" openPrice="58.33" costBasisPrice="58.33" costBasisMoney="758.19" percentOfNAV="3.49" fifoPnlUnrealized="691.7" side="Long" levelOfDetail="SUMMARY" openDateTime="" holdingPeriodDateTime="" vestingDate="" code="" originatingOrderID="" originatingTransactionID="" accruedInt="" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="EUR" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_STOCK_SPLIT = """
<FlexQueryResponse queryName="SplitQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" isin="US45841N1072" currency="USD" position="8" markPrice="64.31" positionValue="514.48" reportDate="2025-12-31" />
      </OpenPositions>
      <CorporateActions>
        <CorporateAction accountId="U1234567" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" isin="US45841N1072" currency="USD" reportDate="2025-06-18" dateTime="2025-06-17;202500" actionDescription="IBKR(US45841N1072) SPLIT 4 FOR 1 (IBKR, INTERACTIVE BROKERS GRO-CL A, US45841N1072)" quantity="6" type="FS" />
      </CorporateActions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_CORPORATE_ACTION_EXCHANGE = """
<FlexQueryResponse queryName="CorporateActionExchangeQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <CorporateActions>
        <CorporateAction accountId="U1234567" assetCategory="STK" symbol="ZT0" description="VIPER ENERGY PARTNERS LP" conid="604732578" isin="US9279591062" currency="USD" reportDate="2023-08-03" dateTime="2023-08-02;202500" actionDescription="ZT0(US9279591062) EXCHANGED TO 1XJ(US64361Q1013)" quantity="-10" type="TC" />
        <CorporateAction accountId="U1234567" assetCategory="STK" symbol="1XJ" description="VIPER ENERGY INC" conid="623598601" isin="US64361Q1013" currency="USD" reportDate="2023-08-03" dateTime="2023-08-02;202500" actionDescription="1XJ(US64361Q1013) EXCHANGED FROM ZT0(US9279591062)" quantity="10" type="TC" />
      </CorporateActions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_WITH_MISSING_ACCOUNT_ENTRIES = """
<FlexQueryResponse queryName="MissingAccountEntryQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <CorporateActions>
        <CorporateAction assetCategory="STK" symbol="DUP" description="DUPLICATE CO" conid="111111" isin="US1111111111" currency="USD" reportDate="2023-08-03" dateTime="2023-08-02;202500" actionDescription="DUP(US1111111111) EXAMPLE" quantity="5" type="TC" levelOfDetail="DETAIL" />
        <CorporateAction accountId="U1234567" assetCategory="STK" symbol="REAL" description="REAL CO" conid="222222" isin="US2222222222" currency="USD" reportDate="2023-08-03" dateTime="2023-08-02;202500" actionDescription="REAL(US2222222222) EXAMPLE" quantity="5" type="TC" />
      </CorporateActions>
      <CashTransactions>
        <CashTransaction type="Broker Interest Received" currency="USD" amount="99.99" description="Pseudo Interest" conid="" symbol="" dateTime="2023-08-15T00:00:00" assetCategory="" levelOfDetail="DETAIL" />
        <CashTransaction accountId="U1234567" type="Broker Interest Received" currency="USD" amount="25.50" description="Interest on Cash" conid="" symbol="" dateTime="2023-08-15T00:00:00" assetCategory="" />
      </CashTransactions>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="REAL" description="REAL CO" conid="222222" isin="US2222222222" currency="USD" position="5" markPrice="10.00" positionValue="50.00" reportDate="2023-12-31" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency currency="USD" endingCash="123.45" fromDate="2023-01-01" toDate="2023-12-31" levelOfDetail="DETAIL" />
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

SAMPLE_IBKR_FLEX_XML_WITH_HYPHEN_ACCOUNT_ENTRIES = """
<FlexQueryResponse queryName="HyphenAccountEntryQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <CorporateActions>
        <CorporateAction accountId="-" assetCategory="STK" symbol="DUP" description="DUPLICATE CO" conid="111111" isin="US1111111111" currency="USD" reportDate="2023-08-03" dateTime="2023-08-02;202500" actionDescription="DUP(US1111111111) EXAMPLE" quantity="5" type="TC" levelOfDetail="SUMMARY" />
        <CorporateAction accountId="U1234567" assetCategory="STK" symbol="REAL" description="REAL CO" conid="222222" isin="US2222222222" currency="USD" reportDate="2023-08-03" dateTime="2023-08-02;202500" actionDescription="REAL(US2222222222) EXAMPLE" quantity="5" type="TC" />
      </CorporateActions>
      <CashTransactions>
        <CashTransaction accountId="-" type="Broker Interest Received" currency="USD" amount="99.99" description="Pseudo Interest" conid="" symbol="" dateTime="2023-08-15T00:00:00" assetCategory="" levelOfDetail="SUMMARY" />
        <CashTransaction accountId="U1234567" type="Broker Interest Received" currency="USD" amount="25.50" description="Interest on Cash" conid="" symbol="" dateTime="2023-08-15T00:00:00" assetCategory="" />
      </CashTransactions>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="REAL" description="REAL CO" conid="222222" isin="US2222222222" currency="USD" position="5" markPrice="10.00" positionValue="50.00" reportDate="2023-12-31" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="-" currency="USD" endingCash="123.45" fromDate="2023-01-01" toDate="2023-12-31" levelOfDetail="SUMMARY" />
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


@pytest.fixture
def sample_ibkr_settings() -> List[IbkrAccountSettings]:
    return [
        IbkrAccountSettings(
            account_number="U1234567",
            broker_name="Interactive Brokers",
            account_name_alias="Test IBKR Account",
            canton="ZH",  # Placeholder
            full_name="Test User",  # Placeholder
        )
    ]


@pytest.fixture
def sample_ibkr_settings_other_account() -> List[IbkrAccountSettings]:
    return [
        IbkrAccountSettings(
            account_number="U7654321",
            broker_name="Interactive Brokers",
            account_name_alias="Test IBKR Account Missing",
            canton="ZH",  # Placeholder
            full_name="Test User Missing",  # Placeholder
        )
    ]


def test_ibkr_import_valid_xml(sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_VALID)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.periodFrom == period_from
        assert tax_statement.periodTo == period_to
        assert tax_statement.taxPeriod == 2023

        # --- Check Securities ---
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1
        depot = tax_statement.listOfSecurities.depot[0]
        assert depot.depotNumber == "U1234567"
        assert len(depot.security) == 2  # MSFT and AAPL

        # MSFT Security
        msft_sec = next(
            (s for s in depot.security if s.securityName == "MICROSOFT CORP (MSFT)"), None
        )
        assert msft_sec is not None
        assert msft_sec.isin == "US5949181045"
        assert msft_sec.currency == "USD"
        assert msft_sec.country == "US"
        assert len(msft_sec.stock) == 2
        # No peroid start stock entry needed because initial position is zero
        assert msft_sec.stock[0].mutation is True  # Trade
        assert msft_sec.stock[0].quantity == Decimal("10")
        assert msft_sec.stock[1].mutation is False
        assert msft_sec.stock[1].referenceDate == date(2024, 1, 1)
        assert msft_sec.stock[1].quantity == Decimal("10")
        assert msft_sec.stock[1].unitPrice == Decimal("300.00")
        assert msft_sec.stock[1].balance == Decimal("3000.00")
        assert all(s.referenceDate != date(2023, 12, 31) for s in msft_sec.stock)

        # Divdend fom cash transaction should be mapped to SecurityPayment
        assert len(msft_sec.payment) == 1
        assert msft_sec.payment[0].name == "MSFT Dividend"
        assert msft_sec.payment[0].amount == Decimal("50.00")
        assert msft_sec.payment[0].paymentDate == date(2023, 9, 5)

        # AAPL Security
        aapl_sec = next((s for s in depot.security if s.securityName == "APPLE INC (AAPL)"), None)
        assert aapl_sec is not None
        assert aapl_sec.isin == "US0378331005"
        assert aapl_sec.country == "IE"
        assert len(aapl_sec.stock) == 3
        # Peroid start stock entry needed because initial position is not zero
        assert aapl_sec.stock[0].mutation is False
        assert aapl_sec.stock[0].quantity == Decimal("5")
        assert aapl_sec.stock[0].referenceDate == date(2023, 1, 1)
        assert aapl_sec.stock[1].mutation is True
        assert aapl_sec.stock[1].quantity == Decimal("-5")  # SELL
        assert aapl_sec.stock[2].mutation is False
        assert aapl_sec.stock[2].quantity == Decimal("0")
        assert aapl_sec.stock[2].referenceDate == date(2024, 1, 1)
        assert all(s.referenceDate != date(2023, 12, 31) for s in aapl_sec.stock)
        assert len(aapl_sec.payment) == 0

        # --- Check Bank Accounts ---
        assert tax_statement.listOfBankAccounts is not None
        assert (
            len(tax_statement.listOfBankAccounts.bankAccount) == 2
        )  # USD account has transactions + balance, EUR account has only balance

        usd_account = next(
            (
                ba
                for ba in tax_statement.listOfBankAccounts.bankAccount
                if ba.bankAccountCurrency == "USD"
            ),
            None,
        )
        assert usd_account is not None
        assert usd_account.bankAccountNumber == "U1234567-USD"

        assert len(usd_account.payment) == 1  # Only interest payment (deposits filtered out)
        interest_payment = next(
            (p for p in usd_account.payment if p.name == "Interest on Cash"), None
        )
        assert interest_payment is not None
        assert interest_payment.amount == Decimal("25.50")

        assert usd_account.taxValue is not None
        assert usd_account.taxValue.balance == Decimal("3148.50")
        assert usd_account.taxValue.referenceDate == date(2023, 12, 31)

        # Check EUR account (should have 0 balance, no payments)
        eur_account = next(
            (
                ba
                for ba in tax_statement.listOfBankAccounts.bankAccount
                if ba.bankAccountCurrency == "EUR"
            ),
            None,
        )
        assert eur_account is not None
        assert eur_account.bankAccountNumber == "U1234567-EUR"
        assert len(eur_account.payment) == 0  # No transactions
        assert eur_account.taxValue is not None
        assert eur_account.taxValue.balance == Decimal("0")
        assert eur_account.taxValue.referenceDate == date(2023, 12, 31)

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_keeps_entries_with_missing_account_id(sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_WITH_MISSING_ACCOUNT_ENTRIES)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1

        depot = tax_statement.listOfSecurities.depot[0]
        assert depot.depotNumber == "U1234567"
        assert len(depot.security) == 2
        security_names = {security.securityName for security in depot.security}
        assert security_names == {"DUPLICATE CO (DUP)", "REAL CO (REAL)"}

        assert tax_statement.listOfBankAccounts is not None
        assert len(tax_statement.listOfBankAccounts.bankAccount) == 1
        bank_account = tax_statement.listOfBankAccounts.bankAccount[0]
        assert bank_account.bankAccountNumber == "U1234567-USD"
        assert bank_account.taxValue is not None
        assert bank_account.taxValue.balance == Decimal("0")
        assert len(bank_account.payment) == 2
        payment_amounts = {payment.amount for payment in bank_account.payment}
        assert payment_amounts == {Decimal("99.99"), Decimal("25.50")}
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_skips_hyphen_account_entries(sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_WITH_HYPHEN_ACCOUNT_ENTRIES)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1

        depot = tax_statement.listOfSecurities.depot[0]
        assert depot.depotNumber == "U1234567"
        assert len(depot.security) == 1
        assert depot.security[0].securityName == "REAL CO (REAL)"

        assert tax_statement.listOfBankAccounts is not None
        assert len(tax_statement.listOfBankAccounts.bankAccount) == 1
        bank_account = tax_statement.listOfBankAccounts.bankAccount[0]
        assert bank_account.bankAccountNumber == "U1234567-USD"
        assert bank_account.taxValue is not None
        assert bank_account.taxValue.balance == Decimal("0")
        assert len(bank_account.payment) == 1
        assert bank_account.payment[0].amount == Decimal("25.50")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_security_payment_quantity_is_none_before_cleanup(sample_ibkr_settings):
    """Test that SecurityPayment.quantity is None for payments derived from CashTransactions (set by cleanup)."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    xml_content_security_payment = f"""
<FlexQueryResponse queryName="SecPaymentQtyTest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="{period_from}" toDate="{period_to}" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <!-- Add a trade to define the security MSFT so it appears in listOfSecurities -->
        <Trade transactionID="5001" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" quantity="1" tradeDate="2023-02-01" settleDateTarget="2023-02-03" tradePrice="250.00" tradeMoney="250.00" buySell="BUY" ibCommission="-0.50" netCash="-250.50" />
      </Trades>
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Dividends" currency="USD" amount="12.34" description="MSFT Corp Dividend" conid="272120" symbol="MSFT" dateTime="2023-05-10T00:00:00" assetCategory="STK" />
        <CashTransaction accountId="U1234567" type="Withholding Tax" currency="USD" amount="-1.85" description="Tax on MSFT Dividend" conid="272120" symbol="MSFT" dateTime="2023-05-10T00:00:00" assetCategory="STK" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0"/>
      </CashReport>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" position="1" markPrice="300.00" positionValue="300.00" reportDate="{period_to}" />
      </OpenPositions>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""
    xml_file_path = "test_sec_payment_qty.xml"
    try:
        with open(xml_file_path, "w") as f:
            f.write(xml_content_security_payment)

        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1

        depot = tax_statement.listOfSecurities.depot[0]
        assert depot.depotNumber == "U1234567"

        msft_security = None
        for sec in depot.security:
            if sec.securityName == "MICROSOFT CORP (MSFT)" and sec.isin == "US5949181045":
                msft_security = sec
                break

        assert msft_security is not None, "MSFT security not found"
        assert msft_security.payment is not None, "MSFT security should have payments"
        assert (
            len(msft_security.payment) == 2
        ), "MSFT security should have two payments (dividend and tax)"

        for payment in msft_security.payment:
            if payment.name == "MSFT Corp Dividend":
                assert (
                    payment.quantity is None
                ), f"Dividend payment quantity for {payment.name} should be None before cleanup"
            elif payment.name == "Tax on MSFT Dividend":
                assert (
                    payment.quantity is None
                ), f"Tax payment quantity for {payment.name} should be None before cleanup"
                assert payment.nonRecoverableTax is None
                assert payment.nonRecoverableTaxAmountOriginal == Decimal("1.85")
                assert payment.broker_label_original == "Withholding Tax"
            else:
                pytest.fail(f"Unexpected payment found: {payment.name}")

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_withholding_tax_reversal_nets_against_withholding(sample_ibkr_settings):
    """A positive 'Withholding Tax' entry (reversal/correction) should reduce the withholding
    total, not be added to dividend income. Reproduces the 30%->15% correction scenario."""
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    xml_content = """
<FlexQueryResponse queryName="WhtaxReversalTest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Trades>
        <Trade transactionID="9001" accountId="U1234567" assetCategory="STK" symbol="VT" description="VANGUARD TOTAL WORLD STOCK ETF" conid="123456" isin="US9220427424" currency="USD" quantity="90" tradeDate="2024-01-15" settleDateTarget="2024-01-17" tradePrice="100.00" tradeMoney="9000.00" buySell="BUY" ibCommission="-1.00" netCash="-9001.00" />
      </Trades>
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Dividends" currency="USD" amount="34.67" description="VT(US9220427424) Cash Dividend USD 0.3852 per Share (Ordinary Dividend)" conid="123456" symbol="VT" isin="US9220427424" dateTime="20250325;202000" assetCategory="STK" />
        <CashTransaction accountId="U1234567" type="Withholding Tax" currency="USD" amount="-10.40" description="VT(US9220427424) Cash Dividend USD 0.3852 per Share - US Tax" conid="123456" symbol="VT" isin="US9220427424" dateTime="20250325;202000" assetCategory="STK" />
        <CashTransaction accountId="U1234567" type="Withholding Tax" currency="USD" amount="10.40" description="VT(US9220427424) Cash Dividend USD 0.3852 per Share - US Tax" conid="123456" symbol="VT" isin="US9220427424" dateTime="20250325;202000" assetCategory="STK" />
        <CashTransaction accountId="U1234567" type="Withholding Tax" currency="USD" amount="-5.20" description="VT(US9220427424) Cash Dividend USD 0.3852 per Share - US Tax" conid="123456" symbol="VT" isin="US9220427424" dateTime="20250325;202000" assetCategory="STK" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="19.07" />
      </CashReport>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="VT" description="VANGUARD TOTAL WORLD STOCK ETF" conid="123456" isin="US9220427424" currency="USD" position="90" markPrice="110.00" positionValue="9900.00" reportDate="2025-12-31" />
      </OpenPositions>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""
    xml_file_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as tmp:
            tmp.write(xml_content)
            xml_file_path = tmp.name

        tax_statement = importer.import_files([xml_file_path])
        depot = tax_statement.listOfSecurities.depot[0]
        vt = next((s for s in depot.security if s.isin == "US9220427424"), None)
        assert vt is not None, 'Security with ISIN "US9220427424" not found in depot'

        assert len(vt.payment) == 4

        payments_by_amount = {p.amount: p for p in vt.payment}

        # Dividend entry: amount set, no withholding fields
        div = payments_by_amount[Decimal("34.67")]
        assert div.nonRecoverableTaxAmountOriginal is None
        assert div.withHoldingTaxClaim is None

        # Initial withholding (-10.40): nonRecoverableTaxAmountOriginal = +10.40
        wht_initial = payments_by_amount[Decimal("-10.40")]
        assert wht_initial.nonRecoverableTaxAmountOriginal == Decimal("10.40")

        # Withholding reversal (+10.40): nonRecoverableTaxAmountOriginal = -10.40 (reduces withholding)
        wht_reversal = payments_by_amount[Decimal("10.40")]
        assert wht_reversal.nonRecoverableTaxAmountOriginal == Decimal("-10.40")
        assert wht_reversal.grossRevenueB is None

        # Corrected withholding (-5.20): nonRecoverableTaxAmountOriginal = +5.20
        wht_corrected = payments_by_amount[Decimal("-5.20")]
        assert wht_corrected.nonRecoverableTaxAmountOriginal == Decimal("5.20")

    finally:
        if xml_file_path is not None and os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_transfer_to_stock(sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_TRANSFER)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        depot = tax_statement.listOfSecurities.depot[0]
        gme_sec = next(
            (s for s in depot.security if s.securityName == "GAMESTOP (GME)"),
            None,
        )
        assert gme_sec is not None
        transfers = [s for s in gme_sec.stock if s.mutation]
        assert len(transfers) == 1
        transfer_stock = transfers[0]
        assert transfer_stock.quantity == Decimal("10")
        assert transfer_stock.name == "INTERNAL Other Account"
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_transfer_lots_not_double_counted(sample_ibkr_settings):
    importer = IbkrImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_TRANSFER_WITH_LOTS)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        depot = tax_statement.listOfSecurities.depot[0]
        goog_sec = next(s for s in depot.security if s.isin == "US02079K1079")
        transfers = [s for s in goog_sec.stock if s.mutation]
        assert len(transfers) == 1
        assert transfers[0].quantity == Decimal("84")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_transfer_quantity_sign_mismatch(sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_TRANSFER_WRONG_SIGN)
        xml_file_path = tmp_file.name

    try:
        with pytest.raises(ValueError):
            importer.import_files([xml_file_path])
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_transfer_with_open_position_no_trades(sample_ibkr_settings):
    """
    Test inbound position transfer with no other transactions.

    When there is only an inbound transfer (FOP) with an OpenPosition at year-end
    but no other trades, the position should be correctly tracked with:
    - Opening balance of 0 at period start
    - A mutation entry for the transfer
    - Closing balance matching the OpenPosition at period end + 1
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_TRANSFER_ONLY_WITH_OPEN_POSITION)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        # Verify securities were created
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1

        depot = tax_statement.listOfSecurities.depot[0]
        assert depot.depotNumber == "U1234567"

        # Find the IWDA security
        iwda_sec = next(
            (s for s in depot.security if s.isin == "IE00B4L5Y983"),
            None,
        )
        assert iwda_sec is not None, "IWDA security should be present"
        assert iwda_sec.currency == "EUR"
        assert iwda_sec.country == "IE"

        # Check stock entries: should have a transfer mutation and a closing balance (no opening balance at period start)
        assert (
            len(iwda_sec.stock) == 2
        ), f"Expected 2 stock entries (transfer, closing), got {len(iwda_sec.stock)}"

        # Transfer mutation should exist
        transfer_mutations = [s for s in iwda_sec.stock if s.mutation]
        assert len(transfer_mutations) == 1, "Should have exactly one transfer mutation"
        transfer = transfer_mutations[0]
        assert transfer.quantity == Decimal(
            "13"
        ), f"Transfer quantity should be 13, got {transfer.quantity}"
        assert transfer.referenceDate == date(2025, 8, 13), "Transfer date should be 2025-08-13"
        assert "FOP" in transfer.name, f"Transfer name should contain 'FOP', got {transfer.name}"

        # Closing balance at period end + 1 should be 13
        end_plus_one = period_to + timedelta(days=1)
        closing_balance = next(
            (s for s in iwda_sec.stock if not s.mutation and s.referenceDate == end_plus_one),
            None,
        )
        assert closing_balance is not None, "Closing balance entry should exist"
        assert closing_balance.quantity == Decimal(
            "13"
        ), f"Closing balance should be 13, got {closing_balance.quantity}"

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_stock_grants_increase_holdings_on_award_dates():
    importer = IbkrImporter(
        period_from=date(2026, 1, 1),
        period_to=date(2026, 12, 31),
        account_settings_list=[],
    )
    sample = Path(__file__).resolve().parents[2] / "samples/import/ibkr/ibkr_grants_repro_2026.xml"

    statement = importer.import_files([str(sample)])
    assert statement.listOfSecurities is not None
    depot = statement.listOfSecurities.depot[0]
    assert depot.depotNumber == "U0000000"
    assert len(depot.security) == 1
    security = depot.security[0]
    assert security.isin == "US45841N1072"
    assert security.currency == "USD"
    assert [(s.referenceDate, s.quantity) for s in security.stock if s.mutation] == [
        (date(2026, 4, 24), Decimal("0.5596")),
        (date(2026, 4, 30), Decimal("0.1316")),
        (date(2026, 5, 29), Decimal("0.1228")),
        (date(2026, 6, 29), Decimal("0.11")),
        (date(2026, 7, 28), Decimal("0.1059")),
        (date(2026, 8, 31), Decimal("0.1032")),
        (date(2026, 9, 29), Decimal("0.1105")),
        (date(2026, 10, 29), Decimal("0.1157")),
        (date(2026, 11, 30), Decimal("0.1223")),
        (date(2026, 12, 16), Decimal("0.7669")),
    ]
    assert all(s.name == "Bonusaktien (Reward Program)" for s in security.stock if s.mutation)

    reconciler = PositionReconciler(security.stock)
    for reference_date, quantity in [
        (date(2026, 1, 1), Decimal("0")),
        (date(2026, 3, 13), Decimal("0")),
        (date(2026, 4, 24), Decimal("0")),
        (date(2026, 6, 12), Decimal("0.8140")),
        (date(2026, 9, 14), Decimal("1.1331")),
        (date(2026, 12, 14), Decimal("1.4816")),
        (date(2027, 1, 1), Decimal("2.2485")),
    ]:
        position = reconciler.synthesize_position_at_date(reference_date)
        assert position is not None
        assert position.quantity == quantity


def test_stock_grant_matches_by_conid_and_preserves_description_and_price(tmp_path):
    xml_path = tmp_path / "grants_conid.xml"
    xml_path.write_text(
        """<?xml version='1.0' encoding='UTF-8'?>
<FlexQueryResponse queryName="Test" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U0000000" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <OpenPositions>
        <OpenPosition currency="USD" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" position="0.75" reportDate="20261231" isin="US45841N1072"/>
      </OpenPositions>
      <StockGrantActivities>
        <StockGrantActivity conid="43645865" reportDate="20260424" awardDate="20260424" vestingDate="20270424" quantity="0.5" price="88.79" activityDescription="Stock Award Grant for Cash Deposit"/>
        <StockGrantActivity conid="43645865" awardDate="20260515" vestingDate="20270515" quantity="0.25" price="0" activityDescription="   "/>
      </StockGrantActivities>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
""",
        encoding="utf-8",
    )

    importer = IbkrImporter(
        period_from=date(2026, 1, 1),
        period_to=date(2026, 12, 31),
        account_settings_list=[],
        render_language="en",
    )
    statement = importer.import_files([str(xml_path)])
    assert statement.listOfSecurities is not None
    security = statement.listOfSecurities.depot[0].security[0]
    mutations = [s for s in security.stock if s.mutation]
    assert [(m.referenceDate, m.quantity, m.unitPrice, m.name) for m in mutations] == [
        (date(2026, 4, 24), Decimal("0.5"), Decimal("88.79"), "Stock Award Grant for Cash Deposit"),
        (date(2026, 5, 15), Decimal("0.25"), None, "Bonus Shares (Reward Program)"),
    ]


@pytest.mark.parametrize(
    "grant_attrs",
    [
        'isin="US0378331005" awardDate="20260424" quantity="1"',
        'conid="265598" awardDate="20260424" quantity="1"',
    ],
)
def test_stock_grant_rejects_unsupported_isin(tmp_path, grant_attrs):
    xml_path = tmp_path / "grants_unsupported_isin.xml"
    xml_path.write_text(
        f"""<?xml version='1.0' encoding='UTF-8'?>
<FlexQueryResponse queryName="Test" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U0000000" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <OpenPositions>
        <OpenPosition currency="USD" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" position="1" reportDate="20261231" isin="US0378331005"/>
      </OpenPositions>
      <StockGrantActivities>
        <StockGrantActivity {grant_attrs}/>
      </StockGrantActivities>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
""",
        encoding="utf-8",
    )

    importer = IbkrImporter(
        period_from=date(2026, 1, 1),
        period_to=date(2026, 12, 31),
        account_settings_list=[],
    )
    with pytest.raises(ValueError, match="US45841N1072"):
        importer.import_files([str(xml_path)])


def test_stock_grant_uses_report_date_for_return_and_rejects_return_without_report_date(tmp_path):
    return_with_report_date = tmp_path / "grant_return.xml"
    return_with_report_date.write_text(
        """<?xml version='1.0' encoding='UTF-8'?>
<FlexQueryResponse queryName="Test" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U0000000" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <OpenPositions>
        <OpenPosition currency="USD" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" position="0.5" reportDate="20261231" isin="US45841N1072"/>
      </OpenPositions>
      <StockGrantActivities>
        <StockGrantActivity isin="US45841N1072" reportDate="20260601" awardDate="20251001" vestingDate="20261001" quantity="-0.5"/>
      </StockGrantActivities>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
""",
        encoding="utf-8",
    )

    importer = IbkrImporter(
        period_from=date(2026, 1, 1),
        period_to=date(2026, 12, 31),
        account_settings_list=[],
    )
    statement = importer.import_files([str(return_with_report_date)])
    assert statement.listOfSecurities is not None
    security = statement.listOfSecurities.depot[0].security[0]
    mutations = [s for s in security.stock if s.mutation]
    assert [(m.referenceDate, m.quantity) for m in mutations] == [
        (date(2026, 6, 1), Decimal("-0.5")),
    ]

    reconciler = PositionReconciler(security.stock)
    opening_pos = reconciler.synthesize_position_at_date(date(2026, 1, 1))
    after_return_pos = reconciler.synthesize_position_at_date(date(2026, 6, 2))
    assert opening_pos is not None
    assert after_return_pos is not None
    assert opening_pos.quantity == Decimal("1.0")
    assert after_return_pos.quantity == Decimal("0.5")

    return_without_report_date = tmp_path / "grant_return_missing_report_date.xml"
    return_without_report_date.write_text(
        """<?xml version='1.0' encoding='UTF-8'?>
<FlexQueryResponse queryName="Test" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U0000000" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <OpenPositions>
        <OpenPosition currency="USD" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" position="0.5" reportDate="20261231" isin="US45841N1072"/>
      </OpenPositions>
      <StockGrantActivities>
        <StockGrantActivity isin="US45841N1072" awardDate="20251001" vestingDate="20261001" quantity="-0.5"/>
      </StockGrantActivities>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="reportDate"):
        importer.import_files([str(return_without_report_date)])


def test_stock_grant_rejects_unmatched_ambiguous_and_cross_account_securities(tmp_path):
    cross_account_xml = tmp_path / "grants_cross_account.xml"
    cross_account_xml.write_text(
        """<?xml version='1.0' encoding='UTF-8'?>
<FlexQueryResponse queryName="Test" type="AF">
  <FlexStatements count="2">
    <FlexStatement accountId="U1111111" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <StockGrantActivities>
        <StockGrantActivity isin="US45841N1072" awardDate="20260424" quantity="0.5"/>
      </StockGrantActivities>
    </FlexStatement>
    <FlexStatement accountId="U2222222" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <OpenPositions>
        <OpenPosition currency="USD" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" position="0.5" reportDate="20261231" isin="US45841N1072"/>
      </OpenPositions>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
""",
        encoding="utf-8",
    )

    importer = IbkrImporter(
        period_from=date(2026, 1, 1),
        period_to=date(2026, 12, 31),
        account_settings_list=[],
    )
    with pytest.raises(ValueError, match="found 0 matching securities"):
        importer.import_files([str(cross_account_xml)])

    ambiguous_xml = tmp_path / "grants_ambiguous.xml"
    ambiguous_xml.write_text(
        """<?xml version='1.0' encoding='UTF-8'?>
<FlexQueryResponse queryName="Test" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1111111" fromDate="20260101" toDate="20261231" period="Year" whenGenerated="20261231;100000">
      <OpenPositions>
        <OpenPosition currency="USD" assetCategory="STK" symbol="IBKR" description="INTERACTIVE BROKERS GRO-CL A" conid="43645865" position="0.5" reportDate="20261231" isin="US45841N1072"/>
        <OpenPosition currency="EUR" assetCategory="STK" symbol="IBKR.EU" description="INTERACTIVE BROKERS GRO-CL A" conid="99999999" position="1.0" reportDate="20261231" isin="US45841N1072"/>
      </OpenPositions>
      <StockGrantActivities>
        <StockGrantActivity isin="US45841N1072" awardDate="20260424" quantity="0.5"/>
      </StockGrantActivities>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="found 2 matching securities"):
        importer.import_files([str(ambiguous_xml)])


def test_open_position_only_no_mutations(sample_ibkr_settings):
    """
    Test OpenPosition only with no mutations.

    When there is only an OpenPosition at year-end but no trades, transfers or
    corporate actions (e.g., position was transferred in a previous year),
    the position should be correctly tracked with:
    - Opening balance matching closing balance at period start
    - Closing balance matching the OpenPosition at period end + 1
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_OPEN_POSITION_ONLY)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        # Verify securities were created
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1

        depot = tax_statement.listOfSecurities.depot[0]

        # Find the IWDA security
        iwda_sec = next(
            (s for s in depot.security if s.isin == "IE00B4L5Y983"),
            None,
        )
        assert iwda_sec is not None, "IWDA security should be present"

        # Check stock entries: should have opening balance and closing balance only
        # No mutations since there were no trades/transfers/corporate actions
        mutations = [s for s in iwda_sec.stock if s.mutation]
        assert len(mutations) == 0, "Should have no mutations"

        balances = [s for s in iwda_sec.stock if not s.mutation]
        assert (
            len(balances) == 2
        ), f"Should have 2 balance entries (opening and closing), got {len(balances)}"

        # Opening balance at period start should be 13 (same as closing, no changes)
        opening_balance = next(
            (s for s in iwda_sec.stock if not s.mutation and s.referenceDate == period_from),
            None,
        )
        assert opening_balance is not None, "Opening balance entry should exist"
        assert opening_balance.quantity == Decimal(
            "13"
        ), f"Opening balance should be 13, got {opening_balance.quantity}"

        # Closing balance at period end + 1 should be 13
        end_plus_one = period_to + timedelta(days=1)
        closing_balance = next(
            (s for s in iwda_sec.stock if not s.mutation and s.referenceDate == end_plus_one),
            None,
        )
        assert closing_balance is not None, "Closing balance entry should exist"
        assert closing_balance.quantity == Decimal(
            "13"
        ), f"Closing balance should be 13, got {closing_balance.quantity}"
        assert closing_balance.unitPrice == Decimal("111.53")
        assert closing_balance.balance == Decimal("1449.89")

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_trade_aggregation(sample_ibkr_settings):
    """Trades on the same day should be aggregated into single entries."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_AGGREGATE)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        depot = tax_statement.listOfSecurities.depot[0]
        msft_sec = next(
            (s for s in depot.security if s.securityName == "MICROSOFT CORP (MSFT)"),
            None,
        )
        aapl_sec = next(
            (s for s in depot.security if s.securityName == "APPLE INC (AAPL)"),
            None,
        )
        assert msft_sec is not None and aapl_sec is not None
        # Should aggregate into a single trade entry per security and ibOrderID if present
        assert len(msft_sec.stock) == 3
        assert msft_sec.stock[0].quantity == Decimal("10")
        assert msft_sec.stock[0].unitPrice == Decimal("280.50")
        assert msft_sec.stock[1].quantity == Decimal("10")
        assert msft_sec.stock[1].unitPrice == Decimal("282.0")
        assert len(aapl_sec.stock) == 3
        assert aapl_sec.stock[1].quantity == Decimal("-5")
        assert aapl_sec.stock[1].unitPrice == Decimal("179.70")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_missing_required_field(sample_ibkr_settings_other_account):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings_other_account,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_MISSING_FIELD)
        xml_file_path = tmp_file.name

    try:
        with pytest.raises(ValueError) as excinfo:
            importer.import_files([xml_file_path])
        assert "Missing required field 'tradeDate'" in str(excinfo.value)
        assert "Trade (Symbol: GOOG)" in str(excinfo.value)  # Check context in error
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_open_position_balance_date_is_day_after_period_end(sample_ibkr_settings):
    """Ensure balances from OpenPositions use period end + 1 as reference date."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_VALID)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        msft_sec = next(
            (
                s
                for s in tax_statement.listOfSecurities.depot[0].security
                if s.securityName == "MICROSOFT CORP (MSFT)"
            ),
            None,
        )
        assert msft_sec is not None

        # The last stock entry should be the balance from OpenPositions at day after period end
        closing_stock = msft_sec.stock[-1]
        assert closing_stock.referenceDate == date(2024, 1, 1)
        assert closing_stock.mutation is False
        assert closing_stock.quantity == Decimal("10")

        # Ensure no stock entry exists on the period end itself
        assert all(s.referenceDate != date(2023, 12, 31) for s in msft_sec.stock)
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_cash_transaction_security_interest_assert(sample_ibkr_settings):
    """CashTransaction with security ID and interest type should raise AssertionError."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_INTEREST_WITH_SECURITY)
        xml_file_path = tmp_file.name

    try:
        with pytest.raises(AssertionError):
            importer.import_files([xml_file_path])
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


# TODO: Add more test cases:
# - XML with multiple accounts (and settings to filter/select one)
# - Different asset types (options, bonds, funds if supported by mapping)
# - More complex scenarios (corporate actions - though these are hard to map without detailed XML spec)
# - FX rates if applicable (though IBKR Flex often provides data in base currency or has fxRateToBase)
# - Empty Trades, OpenPositions, CashTransactions sections
# - File not found, invalid XML format (not ibflex parseable)
# - Test for dividend mapping to SecurityPayment if that logic changes in importer.
#   Currently, the MSFT dividend is expected in BankAccountPayment.
#   If MSFT dividend were to be mapped to SecurityPayment for MSFT security:
#   assert len(msft_sec.payment) == 2
#   dividend_payment = next((p for p in msft_sec.payment if "Dividend" in p.name), None)
#   assert dividend_payment is not None
#   assert dividend_payment.amount == Decimal("50.00")
#   And then assert only 1 payment (Initial Deposit) in the BankAccount.
#   assert len(usd_account.payment) == 1

# fmt: off
# Parameterized test data for client information
CLIENT_INFO_TEST_CASES = [
    # Scenario 1: name provided
    {
        "account_info_xml": """
          <AccountInformation accountId="U9876543" acctAlias="Test Alias" name="John Doe" />""",
        "expected_client_number": "U9876543",
        "expected_first_name": "John",
        "expected_last_name": "Doe",
        "description": "name present in AccountInformation",
    },
    # Scenario 2: Different name
    {
        "account_info_xml": """
          <AccountInformation accountId="U9876544" acctAlias="Another Alias" name="Jane Smith" />""",
        "expected_client_number": "U9876544",
        "expected_first_name": "Jane",
        "expected_last_name": "Smith",
        "description": "different name present in AccountInformation",
    },
    # Scenario 3: No name provided; client is still created from accountId
    {
        "account_info_xml": """
          <AccountInformation accountId="U9876545" acctAlias="Third Alias" />""",
        "expected_client_number": "U9876545",
        "expected_first_name": None,
        "expected_last_name": None,
        "description": "No name field present, client should include accountId",
    },
    # Scenario 4: Empty name provided; client is still created from accountId
    {
        "account_info_xml": """
          <AccountInformation accountId="U9876546" acctAlias="Fourth Alias" name="" />""",
        "expected_client_number": "U9876546",
        "expected_first_name": None,
        "expected_last_name": None,
        "description": "Empty name field present, client should include accountId",
    },
    # Scenario 5: Whitespace-only name provided; client is still created from accountId
    {
        "account_info_xml": """
          <AccountInformation accountId="U9876547" acctAlias="Fifth Alias" name="   " />""",
        "expected_client_number": "U9876547",
        "expected_first_name": None,
        "expected_last_name": None,
        "description": "Whitespace-only name field present, client should include accountId",
    },
    # Scenario 6: Other attributes present but no name; client is still created from accountId
    {
        "account_info_xml": """
          <AccountInformation accountId="U9876548" acctAlias="Sixth Alias" street="123 Main St" city="New York" />""",
        "expected_client_number": "U9876548",
        "expected_first_name": None,
        "expected_last_name": None,
        "description": "Other attributes present but no name field, client should include accountId",
    },
]
# fmt: on


@pytest.mark.parametrize("client_data", CLIENT_INFO_TEST_CASES)
def test_import_files_with_client_information(client_data, sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    # Use the accountId from the test case for settings, or a default if not applicable
    account_id_for_settings = client_data["expected_client_number"] or "U0000000"
    settings = [
        IbkrAccountSettings(
            account_number=account_id_for_settings,  # This is not directly used by client creation from XML accountId
            broker_name="Interactive Brokers",
            account_name_alias="Client Test Account",
            canton="ZH",
            full_name="Test User",
        )
    ]

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=settings,  # Use the dynamic settings
    )

    # Construct a minimal valid FlexQueryResponse with the specific AccountInformation
    # Basic structure that includes Trades to avoid "No Flex statements" warning if no trades are present
    # and to ensure `all_flex_statements` is populated.
    xml_content = f"""
<FlexQueryResponse queryName="ClientTestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="{client_data.get('expected_client_number', 'U0000000')}" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      {client_data["account_info_xml"]}
      <Trades>
        <Trade transactionID="3001" accountId="{client_data.get('expected_client_number', 'U0000000')}" assetCategory="STK" symbol="TEST" description="TEST STOCK" conid="00000" currency="USD" quantity="1" tradeDate="2023-01-01" settleDateTarget="2023-01-01" tradePrice="10" tradeMoney="10" buySell="BUY" ibCommission="0" netCash="-10" />
      </Trades>
      <CashReport>
        <CashReportCurrency accountId="{client_data.get('expected_client_number', 'U0000000')}" currency="USD" endingCash="0"/>
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None

        if (
            client_data["expected_client_number"] is None
            and client_data["expected_last_name"] is None
        ):
            # Scenario where no client should be created
            assert (
                not hasattr(tax_statement, "client")
                or tax_statement.client is None
                or len(tax_statement.client) == 0
            )
        else:
            assert hasattr(tax_statement, "client")
            assert tax_statement.client is not None
            assert len(tax_statement.client) == 1
            client_obj = tax_statement.client[0]
            assert isinstance(client_obj, Client)
            assert client_obj.clientNumber == client_data["expected_client_number"]
            assert client_obj.firstName == client_data["expected_first_name"]
            assert client_obj.lastName == client_data["expected_last_name"]
            # Optional: Log details for easier debugging if a test case fails
            # print(f"Test: {client_data['description']}")
            # print(f"  Expected: clientNumber={client_data['expected_client_number']}, firstName={client_data['expected_first_name']}, lastName={client_data['expected_last_name']}")
            # print(f"  Actual:   clientNumber={client_obj.clientNumber}, firstName={client_obj.firstName}, lastName={client_obj.lastName}")

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_import_files_with_firstname_and_name(monkeypatch, sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    class DummyAccountInfo:
        def __init__(self) -> None:
            self.accountId = "U1111111"
            self.name = "Bob Builder"
            self.firstName = "Bob"
            self.lastName = None
            self.accountHolderName = None
            self.dateOpened = None
            self.dateClosed = None
            self.stateResidentialAddress = None

    class DummyFlexStatement:
        def __init__(self) -> None:
            self.accountId = "U1111111"
            self.fromDate = period_from
            self.toDate = period_to
            self.AccountInformation = DummyAccountInfo()
            self.Trades = []
            self.OpenPositions = []
            self.Transfers = []
            self.CorporateActions = []
            self.CashTransactions = []
            self.CashReport = []
            self.StockGrantActivities = []

    class DummyResponse:
        def __init__(self) -> None:
            self.FlexStatements = [DummyFlexStatement()]

    def fake_parse(_filename):
        return DummyResponse()

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    monkeypatch.setattr(ibflex_parser, "parse", fake_parse)

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write("<FlexQueryResponse></FlexQueryResponse>")
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement.client is not None
        assert len(tax_statement.client) == 1
        client_obj = tax_statement.client[0]
        assert client_obj.firstName == "Bob"
        assert client_obj.lastName == "Builder"
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_base_summary_currency_filtered_out(sample_ibkr_settings):
    """Test that BASE_SUMMARY currency entries are filtered out and not included in bank accounts."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    # Create XML with BASE_SUMMARY currency alongside real currencies
    xml_content = """
<FlexQueryResponse queryName="BaseSummaryTestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <Trade transactionID="4001" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" currency="USD" quantity="10" tradeDate="2023-03-15" settleDateTarget="2023-03-17" tradePrice="280.00" tradeMoney="2800.00" buySell="BUY" ibCommission="-1.00" netCash="-2801.00" />
      </Trades>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="1500.00" fromDate="2023-01-01" toDate="2023-12-31" />
        <CashReportCurrency accountId="U1234567" currency="EUR" startingCash="0" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
        <CashReportCurrency accountId="U1234567" currency="BASE_SUMMARY" startingCash="0" endingCash="189947.764908952" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None

        # Should have bank accounts for USD and EUR, but not BASE_SUMMARY
        assert tax_statement.listOfBankAccounts is not None
        bank_accounts = tax_statement.listOfBankAccounts.bankAccount
        assert len(bank_accounts) == 2  # USD and EUR only

        # Verify currencies present
        currencies = {ba.bankAccountCurrency for ba in bank_accounts}
        assert currencies == {"USD", "EUR"}

        # Verify BASE_SUMMARY is not present
        assert "BASE_SUMMARY" not in currencies

        # Verify account numbers don't contain BASE_SUMMARY
        account_numbers = {
            str(ba.bankAccountNumber) for ba in bank_accounts if ba.bankAccountNumber
        }
        base_summary_accounts = {num for num in account_numbers if "BASE_SUMMARY" in num}
        assert len(base_summary_accounts) == 0

        # Verify we can find the expected accounts
        usd_account = next((ba for ba in bank_accounts if ba.bankAccountCurrency == "USD"), None)
        eur_account = next((ba for ba in bank_accounts if ba.bankAccountCurrency == "EUR"), None)

        assert usd_account is not None
        assert eur_account is not None
        assert usd_account.bankAccountNumber == "U1234567-USD"
        assert eur_account.bankAccountNumber == "U1234567-EUR"

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_corporate_action_stock_split_creates_mutation(sample_ibkr_settings):
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_STOCK_SPLIT)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement.listOfSecurities is not None
        depot = tax_statement.listOfSecurities.depot[0]
        ibkr_sec = next(
            (s for s in depot.security if s.securityName == "INTERACTIVE BROKERS GRO-CL A (IBKR)"),
            None,
        )
        assert ibkr_sec is not None

        split_mutation = next(
            (s for s in ibkr_sec.stock if s.mutation and s.referenceDate == date(2025, 6, 18)),
            None,
        )
        assert split_mutation is not None
        assert split_mutation.quantity == Decimal("6")
        assert "SPLIT 4 FOR 1" in split_mutation.name

        opening_balance = next(
            (s for s in ibkr_sec.stock if not s.mutation and s.referenceDate == period_from),
            None,
        )
        assert opening_balance is not None
        assert opening_balance.quantity == Decimal("2")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_corporate_action_exchange_creates_mutations(sample_ibkr_settings):
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_CORPORATE_ACTION_EXCHANGE)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement.listOfSecurities is not None
        depot = tax_statement.listOfSecurities.depot[0]

        for isin in ("US9279591062", "US64361Q1013"):
            security = next((s for s in depot.security if s.isin == isin), None)
            assert security is not None
            mutation = next((s for s in security.stock if s.mutation), None)
            assert mutation is not None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_bank_account_names_always_set(sample_ibkr_settings):
    """Test that bank account names are always set for all currencies with closing balances."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    # Create XML with multiple currencies including 0 balance ones
    xml_content = f"""
<FlexQueryResponse queryName="BankAccountNamesTestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U7890123" fromDate="{period_from}" toDate="{period_to}" period="Year" whenGenerated="2024-01-15T10:00:00">
      <CashReport>
        <CashReportCurrency accountId="U7890123" currency="USD" endingCash="1500.00" />
        <CashReportCurrency accountId="U7890123" currency="EUR" endingCash="0" />
        <CashReportCurrency accountId="U7890123" currency="GBP" endingCash="250.75" />
      </CashReport>
      <CashTransactions>
        <CashTransaction accountId="U7890123" type="Broker Interest Received" currency="USD" amount="15.00" description="Interest on USD Cash" conid="" symbol="" dateTime="2023-06-15T00:00:00" assetCategory="" />
      </CashTransactions>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
    """

    xml_file_path = "test_bank_account_names.xml"
    try:
        with open(xml_file_path, "w") as f:
            f.write(xml_content)

        tax_statement = importer.import_files([xml_file_path])

        # Verify that bank accounts are created for all currencies
        assert tax_statement.listOfBankAccounts is not None
        assert len(tax_statement.listOfBankAccounts.bankAccount) == 3

        # Check that all bank accounts have names set
        for bank_account in tax_statement.listOfBankAccounts.bankAccount:
            assert bank_account.bankAccountName is not None
            assert bank_account.bankAccountName != ""

            # Check the naming pattern: "<AccountId> <Currency> position"
            currency = bank_account.bankAccountCurrency
            expected_name = f"U7890123 {currency}"
            assert bank_account.bankAccountName == expected_name

        # Verify specific accounts
        currencies_found = {
            ba.bankAccountCurrency for ba in tax_statement.listOfBankAccounts.bankAccount
        }
        assert currencies_found == {"USD", "EUR", "GBP"}

        # Verify USD account has interest payment
        usd_account = next(
            ba
            for ba in tax_statement.listOfBankAccounts.bankAccount
            if ba.bankAccountCurrency == "USD"
        )
        assert len(usd_account.payment) == 1
        assert usd_account.payment[0].name == "Interest on USD Cash"

        # Verify EUR account has no payments but still has name
        eur_account = next(
            ba
            for ba in tax_statement.listOfBankAccounts.bankAccount
            if ba.bankAccountCurrency == "EUR"
        )
        assert len(eur_account.payment) == 0
        assert eur_account.bankAccountName == "U7890123 EUR"

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_canton_extraction(sample_ibkr_settings):
    """Test that canton is extracted from IBKR stateResidentialAddress."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    # Create XML with AccountInformation containing stateResidentialAddress
    xml_with_canton = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" stateResidentialAddress="CH-ZH" />
      <Trades>
        <Trade transactionID="1001" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" issuerCountryCode="US" currency="USD" quantity="10" tradeDate="2023-03-15" settleDateTarget="2023-03-17" tradePrice="280.00" tradeMoney="2800.00" buySell="BUY" ibCommission="-1.00" ibCommissionCurrency="USD" netCash="-2801.00" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" issuerCountryCode="US" currency="USD" position="10" markPrice="300.00" positionValue="3000.00" reportDate="2023-12-31" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="1000.00" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_with_canton)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None

        # Verify canton was extracted and set
        assert tax_statement.canton == "ZH"

        # Verify client was created (from name field)
        assert tax_statement.client is not None
        assert len(tax_statement.client) == 1
        assert tax_statement.client[0].lastName == "Doe"

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_canton_extraction_different_cantons(sample_ibkr_settings):
    """Test canton extraction works with different Swiss cantons."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    test_cantons = ["ZH", "BE", "GE", "VD", "ZG", "TI"]

    for canton in test_cantons:
        xml_content = f"""
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="Jane Smith" stateResidentialAddress="CH-{canton}" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

        importer = IbkrImporter(
            period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
        )

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
            tmp_file.write(xml_content)
            xml_file_path = tmp_file.name

        try:
            tax_statement = importer.import_files([xml_file_path])
            assert tax_statement is not None
            assert (
                tax_statement.canton == canton
            ), f"Expected canton {canton}, got {tax_statement.canton}"
        finally:
            if os.path.exists(xml_file_path):
                os.remove(xml_file_path)


def test_ibkr_import_canton_extraction_invalid_format(sample_ibkr_settings):
    """Test that invalid canton formats are handled gracefully."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    # Test with non-CH country code
    xml_with_invalid_country = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" stateResidentialAddress="US-NY" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_with_invalid_country)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        # Canton should not be set for non-CH address
        assert tax_statement.canton is None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_canton_extraction_invalid_swiss_canton(sample_ibkr_settings):
    """Test that invalid Swiss canton codes are handled gracefully."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    # Test with invalid Swiss canton code
    xml_with_invalid_canton = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" stateResidentialAddress="CH-XX" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_with_invalid_canton)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        # Canton should not be set for invalid canton code
        assert tax_statement.canton is None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_account_dates_set_on_bank_accounts(sample_ibkr_settings):
    """Test that dateOpened and dateClosed from AccountInformation are set on bank accounts."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    xml_with_dates = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" dateOpened="2023-05-29" dateClosed="" />
      <Trades>
        <Trade transactionID="1001" accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" issuerCountryCode="US" currency="USD" quantity="10" tradeDate="2023-06-15" settleDateTarget="2023-06-17" tradePrice="280.00" tradeMoney="2800.00" buySell="BUY" ibCommission="-1.00" ibCommissionCurrency="USD" netCash="-2801.00" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="MSFT" description="MICROSOFT CORP" conid="272120" isin="US5949181045" issuerCountryCode="US" currency="USD" position="10" markPrice="300.00" positionValue="3000.00" reportDate="2023-12-31" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="1000.00" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_with_dates)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None

        # Verify bank accounts have the opening date set
        assert tax_statement.listOfBankAccounts is not None
        for ba in tax_statement.listOfBankAccounts.bankAccount:
            assert ba.openingDate == date(
                2023, 5, 29
            ), f"Expected openingDate 2023-05-29 on account {ba.bankAccountNumber}, got {ba.openingDate}"
            # dateClosed was empty, so should be None
            assert (
                ba.closingDate is None
            ), f"Expected closingDate None on account {ba.bankAccountNumber}, got {ba.closingDate}"
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_account_dates_both_set(sample_ibkr_settings):
    """Test that both dateOpened and dateClosed are set when provided."""
    period_from = date(2024, 1, 1)
    period_to = date(2024, 12, 31)

    xml_with_both_dates = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2024-01-01" toDate="2024-12-31" period="Year" whenGenerated="2025-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" dateOpened="2024-03-01" dateClosed="2024-09-15" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="0" fromDate="2024-01-01" toDate="2024-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_with_both_dates)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.listOfBankAccounts is not None
        for ba in tax_statement.listOfBankAccounts.bankAccount:
            assert ba.openingDate == date(2024, 3, 1)
            assert ba.closingDate == date(2024, 9, 15)
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_account_dates_scoped_to_own_statement(sample_ibkr_settings):
    """Test that dates from one flex statement do not leak to bank accounts of another."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    # Two flex statements in a single response: first account has dates, second does not
    xml_two_accounts = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="2">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" dateOpened="2023-05-29" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="500.00" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
    <FlexStatement accountId="U7777777" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U7777777" name="Jane Smith" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U7777777" currency="EUR" startingCash="0" endingCash="100.00" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    settings = [
        IbkrAccountSettings(
            account_number="U1234567",
            broker_name="Interactive Brokers",
            account_name_alias="Acct 1",
            canton="ZH",
            full_name="John Doe",
        ),
        IbkrAccountSettings(
            account_number="U7777777",
            broker_name="Interactive Brokers",
            account_name_alias="Acct 2",
            canton="ZH",
            full_name="Jane Smith",
        ),
    ]

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_two_accounts)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.listOfBankAccounts is not None
        assert len(tax_statement.listOfBankAccounts.bankAccount) == 2

        acct1_ba = next(
            (
                ba
                for ba in tax_statement.listOfBankAccounts.bankAccount
                if ba.bankAccountCurrency == "USD"
            ),
            None,
        )
        acct2_ba = next(
            (
                ba
                for ba in tax_statement.listOfBankAccounts.bankAccount
                if ba.bankAccountCurrency == "EUR"
            ),
            None,
        )
        assert acct1_ba is not None
        assert acct2_ba is not None

        # U1234567 has dateOpened -> should be set on its bank accounts
        assert acct1_ba.openingDate == date(2023, 5, 29)
        assert acct1_ba.closingDate is None

        # U7777777 has no dates -> should NOT inherit U1234567's dates
        assert (
            acct2_ba.openingDate is None
        ), f"U7777777 bank account should have openingDate=None but got {acct2_ba.openingDate}"
        assert acct2_ba.closingDate is None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_account_dates_not_set_when_absent(sample_ibkr_settings):
    """Test that openingDate/closingDate are None when AccountInformation has no dates."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    xml_no_dates = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <AccountInformation accountId="U1234567" name="John Doe" />
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="0" endingCash="100.00" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_no_dates)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.listOfBankAccounts is not None
        for ba in tax_statement.listOfBankAccounts.bankAccount:
            assert ba.openingDate is None
            assert ba.closingDate is None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_ibkr_import_canton_extraction_no_account_info(sample_ibkr_settings):
    """Test that missing AccountInformation doesn't cause errors."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    xml_without_account_info = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades />
      <OpenPositions />
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_without_account_info)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        # Canton should not be set without AccountInformation
        assert tax_statement.canton is None
        # Client should also not be created
        assert len(tax_statement.client) == 0
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


# ---------------------------------------------------------------------------
# Unknown-attribute tolerance tests
#
# The production driver (steuerauszug.py) calls
# ibflex.enable_unknown_attribute_tolerance() before importing IBKR data so
# that new fields added by Interactive Brokers don't break parsing.  Tests
# keep the default *strict* mode to catch regressions; the tests below
# explicitly toggle tolerance to verify the feature works.
# See: https://github.com/vroonhof/opensteuerauszug/issues/48
# ---------------------------------------------------------------------------

# XML fragment with fabricated unknown attributes on known element types.
_XML_WITH_UNKNOWN_ATTRS = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <Trade transactionID="3001" accountId="U1234567" assetCategory="STK"
               symbol="MSFT" description="MICROSOFT CORP" conid="272120"
               isin="US5949181045" currency="USD" quantity="10"
               tradeDate="2023-03-15" settleDateTarget="2023-03-17"
               tradePrice="280.00" tradeMoney="2800.00" buySell="BUY"
               ibCommission="-1.00" ibCommissionCurrency="USD" netCash="-2801.00"
               futureField="some_value" newMetric="42" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="MSFT"
                      description="MICROSOFT CORP" conid="272120"
                      isin="US5949181045" currency="USD" position="10"
                      markPrice="300.00" positionValue="3000.00"
                      reportDate="2023-12-31" extraInfo="hello" />
      </OpenPositions>
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Dividends" currency="USD"
                         amount="50.00" description="MSFT Dividend"
                         conid="272120" symbol="MSFT"
                         dateTime="2023-09-05T00:00:00" assetCategory="STK"
                         unknownFlag="Y" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD"
                            startingCash="0" endingCash="3148.50"
                            fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# XML fragment with an entirely unknown element type inside FlexStatement.
_XML_WITH_UNKNOWN_ELEMENT = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <Trades>
        <Trade transactionID="4001" accountId="U1234567" assetCategory="STK"
               symbol="AAPL" description="APPLE INC" conid="265598"
               isin="US0378331005" currency="USD" quantity="5"
               tradeDate="2023-06-20" settleDateTarget="2023-06-22"
               tradePrice="180.00" tradeMoney="900.00" buySell="BUY"
               ibCommission="-0.50" ibCommissionCurrency="USD" netCash="-900.50" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="AAPL"
                      description="APPLE INC" conid="265598"
                      isin="US0378331005" currency="USD" position="5"
                      markPrice="190.00" positionValue="950.00"
                      reportDate="2023-12-31" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD"
                            startingCash="0" endingCash="0"
                            fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
      <HypotheticalNewSection>
        <HypotheticalNewEntry accountId="U1234567" someField="value" anotherField="123" />
      </HypotheticalNewSection>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


@pytest.fixture()
def _enable_unknown_attribute_tolerance():
    """Temporarily enable ibflex unknown-attribute tolerance for a single test."""
    import ibflex

    ibflex.enable_unknown_attribute_tolerance()
    yield
    ibflex.disable_unknown_attribute_tolerance()


def test_strict_mode_rejects_unknown_xml_attributes(sample_ibkr_settings):
    """In strict mode (the default for tests), unknown attributes must raise an error."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(_XML_WITH_UNKNOWN_ATTRS)
        xml_file_path = tmp_file.name

    try:
        with pytest.raises((ValueError, RuntimeError)):
            importer.import_files([xml_file_path])
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


@pytest.mark.usefixtures("_enable_unknown_attribute_tolerance")
def test_unknown_xml_attributes_are_silently_ignored(sample_ibkr_settings):
    """With tolerance enabled, unknown attributes must not break parsing.

    The production driver enables this mode before importing IBKR data so
    that new fields added by Interactive Brokers are silently ignored.
    """
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(_XML_WITH_UNKNOWN_ATTRS)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1
        depot = tax_statement.listOfSecurities.depot[0]
        assert len(depot.security) == 1
        assert "MICROSOFT" in depot.security[0].securityName
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


@pytest.mark.usefixtures("_enable_unknown_attribute_tolerance")
def test_unknown_xml_element_types_are_silently_ignored(sample_ibkr_settings):
    """With tolerance enabled, unknown element types must not break parsing.

    IB may add entirely new XML element types (e.g. a hypothetical
    <NewReportSection>).  The tolerance mode must skip these gracefully.
    """
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(_XML_WITH_UNKNOWN_ELEMENT)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])
        assert tax_statement is not None
        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_withholding_tax_cash_transactions_are_mapped_to_security_tax_fields(sample_ibkr_settings):
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    xml_content = f"""
<FlexQueryResponse queryName="WithholdingTaxMapping" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U123456" fromDate="{period_from}" toDate="{period_to}" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Trades>
        <Trade transactionID="7001" accountId="U123456" assetCategory="STK" symbol="IREN" description="INFRACORE HOLDING AG" conid="238751851" isin="CH0325094297" issuerCountryCode="CH" currency="CHF" quantity="10" tradeDate="2025-01-10" settleDateTarget="2025-01-14" tradePrice="10" tradeMoney="100" buySell="BUY" ibCommission="-1" netCash="-101" />
        <Trade transactionID="7002" accountId="U123456" assetCategory="STK" symbol="ASML" description="ASML HOLDING" conid="117589399" isin="NL0010273215" issuerCountryCode="NL" currency="EUR" quantity="1" tradeDate="2025-01-10" settleDateTarget="2025-01-14" tradePrice="700" tradeMoney="700" buySell="BUY" ibCommission="-1" netCash="-701" />
      </Trades>
      <CashTransactions>
        <CashTransaction accountId="U123456" currency="CHF" assetCategory="STK" subCategory="COMMON" symbol="IREN" description="IREN(CH0325094297) CASH DIVIDEND CHF 2.60 PER SHARE - CH TAX" conid="238751851" isin="CH0325094297" issuerCountryCode="CH" dateTime="2025-05-12;202000" amount="-1234.56" type="Withholding Tax" levelOfDetail="DETAIL" />
        <CashTransaction accountId="U123456" currency="EUR" assetCategory="STK" subCategory="COMMON" symbol="ASML" description="ASML(NL0010273215) CASH DIVIDEND EUR 1.52 PER SHARE - NL TAX" conid="117589399" isin="NL0010273215" issuerCountryCode="NL" dateTime="2025-02-19;202000" amount="-1.13" type="Withholding Tax" levelOfDetail="DETAIL" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U123456" currency="CHF" endingCash="0"/>
        <CashReportCurrency accountId="U123456" currency="EUR" endingCash="0"/>
      </CashReport>
      <OpenPositions>
        <OpenPosition accountId="U123456" assetCategory="STK" symbol="IREN" description="INFRACORE HOLDING AG" conid="238751851" isin="CH0325094297" currency="CHF" position="10" markPrice="12" positionValue="120" reportDate="{period_to}" />
        <OpenPosition accountId="U123456" assetCategory="STK" symbol="ASML" description="ASML HOLDING" conid="117589399" isin="NL0010273215" currency="EUR" position="1" markPrice="750" positionValue="750" reportDate="{period_to}" />
      </OpenPositions>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement.listOfSecurities is not None
        assert len(tax_statement.listOfSecurities.depot) == 1
        securities = tax_statement.listOfSecurities.depot[0].security

        ireen = next(security for security in securities if security.isin == "CH0325094297")
        asml = next(security for security in securities if security.isin == "NL0010273215")

        assert len(ireen.payment) == 1
        assert (
            ireen.payment[0].name == "IREN(CH0325094297) CASH DIVIDEND CHF 2.60 PER SHARE - CH TAX"
        )
        assert ireen.payment[0].broker_label_original == "Withholding Tax"
        assert ireen.payment[0].amount == Decimal("-1234.56")
        assert ireen.payment[0].withHoldingTaxClaim == Decimal("1234.56")
        assert ireen.payment[0].nonRecoverableTax is None
        assert ireen.payment[0].nonRecoverableTaxAmountOriginal is None

        assert len(asml.payment) == 1
        assert (
            asml.payment[0].name == "ASML(NL0010273215) CASH DIVIDEND EUR 1.52 PER SHARE - NL TAX"
        )
        assert asml.payment[0].broker_label_original == "Withholding Tax"
        assert asml.payment[0].amount == Decimal("-1.13")
        assert asml.payment[0].nonRecoverableTax is None
        assert asml.payment[0].nonRecoverableTaxAmountOriginal == Decimal("1.13")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


# Anonymized from real IBKR Flex Query export (Yield Enhancement Income program).
# Original lines (conid/assetCategory/symbol/isin all empty):
#
# <CashTransaction accountId="U1234567" acctAlias="" model="" currency="CHF"
#   fxRateToBase="1" assetCategory="" subCategory="" symbol=""
#   description="WITHHOLDING @ 30% ON YIELD ENHANCEMENT INCOME  FOR FEB-2025"
#   conid="" securityID="" securityIDType="" cusip="" isin="" figi=""
#   listingExchange="" ... amount="-0.32" type="Withholding Tax" ...
#   levelOfDetail="DETAIL" ... />
#
# <CashTransaction accountId="U1234567" acctAlias="" model="" currency="CHF"
#   fxRateToBase="1" assetCategory="" subCategory="" symbol=""
#   description="CANCEL WITHHOLDING ON YIELD ENHANCEMENT INCOME  FOR FEB-2025"
#   conid="" securityID="" securityIDType="" cusip="" isin="" figi=""
#   listingExchange="" ... amount="0.32" type="Withholding Tax" ...
#   levelOfDetail="DETAIL" ... />
SAMPLE_IBKR_FLEX_XML_WHTAX_NO_SECURITY = """
<FlexQueryResponse queryName="WhtaxNoSecurityTest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <CashTransactions>
        <CashTransaction accountId="U1234567" acctAlias="" model="" currency="CHF" fxRateToBase="1" assetCategory="" subCategory="" symbol="" description="WITHHOLDING @ 30% ON YIELD ENHANCEMENT INCOME  FOR FEB-2025" conid="" securityID="" securityIDType="" cusip="" isin="" figi="" listingExchange="" underlyingConid="" underlyingSymbol="" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="" multiplier="0" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20250305" settleDate="20250305" availableForTradingDate="" amount="-0.32" type="Withholding Tax" tradeID="" code="" transactionID="90000001" reportDate="20250305" exDate="" clientReference="" actionID="" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
        <CashTransaction accountId="U1234567" acctAlias="" model="" currency="CHF" fxRateToBase="1" assetCategory="" subCategory="" symbol="" description="CANCEL WITHHOLDING ON YIELD ENHANCEMENT INCOME  FOR FEB-2025" conid="" securityID="" securityIDType="" cusip="" isin="" figi="" listingExchange="" underlyingConid="" underlyingSymbol="" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="" multiplier="0" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20250319" settleDate="20250319" availableForTradingDate="" amount="0.32" type="Withholding Tax" tradeID="" code="" transactionID="90000002" reportDate="20250319" exDate="" clientReference="" actionID="" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
        <CashTransaction accountId="U1234567" acctAlias="" model="" currency="USD" fxRateToBase="0.85914" assetCategory="" subCategory="" symbol="" description="WITHHOLDING @ 30% ON CREDIT INT FOR MAR-2025" conid="" securityID="" securityIDType="" cusip="" isin="" figi="" listingExchange="" underlyingConid="" underlyingSymbol="" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="" multiplier="0" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20250403" settleDate="20250403" availableForTradingDate="" amount="-5.99" type="Withholding Tax" tradeID="" code="" transactionID="90000003" reportDate="20250403" exDate="" clientReference="" actionID="" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
        <CashTransaction accountId="U1234567" acctAlias="" model="" currency="USD" fxRateToBase="0.82385" assetCategory="" subCategory="" symbol="" description="CANCEL WITHHOLDING ON CREDIT INT FOR MAR-2025" conid="" securityID="" securityIDType="" cusip="" isin="" figi="" listingExchange="" underlyingConid="" underlyingSymbol="" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="" multiplier="0" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20250429" settleDate="20250429" availableForTradingDate="" amount="5.99" type="Withholding Tax" tradeID="" code="" transactionID="90000004" reportDate="20250429" exDate="" clientReference="" actionID="" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="CHF" endingCash="1000.00" />
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="500.00" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_withholding_tax_without_security_is_ignored(sample_ibkr_settings):
    """Withholding tax not linked to a security (e.g. credit interest or yield enhancement)
    should be skipped without raising ValueError or creating BankAccountPayments (which would
    otherwise cause negative deductions to be moved to Schulden/liabilities and positive
    cancellations to be taxed as bank interest income)."""

    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_WHTAX_NO_SECURITY)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement.listOfBankAccounts is not None
        assert len(tax_statement.listOfBankAccounts.bankAccount) == 2

        accounts_by_num = {
            ba.bankAccountNumber: ba for ba in tax_statement.listOfBankAccounts.bankAccount
        }
        chf_account = accounts_by_num["U1234567-CHF"]
        assert chf_account.taxValue is not None
        assert chf_account.taxValue.balance == Decimal("1000.00")
        assert chf_account.payment == []

        usd_account = accounts_by_num["U1234567-USD"]
        assert usd_account.taxValue is not None
        assert usd_account.taxValue.balance == Decimal("500.00")
        assert usd_account.payment == []
        assert tax_statement.listOfLiabilities is None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_trade_unit_price_set_when_not_zero(sample_ibkr_settings):
    """Test that unitPrice is set when trade_price != Decimal(0)."""
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    xml_content = f"""
<FlexQueryResponse queryName="UnitPriceNonZeroTest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="{period_from}" toDate="{period_to}" period="Year" whenGenerated="2025-12-31T10:00:00">
      <Trades>
        <Trade transactionID="1" accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" issuerCountryCode="US" currency="USD" quantity="10" tradeDate="2025-03-15" settleDateTarget="2025-03-17" tradePrice="150.50" tradeMoney="1505.00" buySell="BUY" ibCommission="-1.00" netCash="-1506.00" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" issuerCountryCode="US" currency="USD" position="10" markPrice="160.00" positionValue="1600.00" reportDate="{period_to}" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0"/>
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement.listOfSecurities is not None
        securities = tax_statement.listOfSecurities.depot[0].security
        apple = next(security for security in securities if security.isin == "US0378331005")

        # Verify the trade mutation has unitPrice set
        trade_mutations = [s for s in apple.stock if s.mutation]
        assert len(trade_mutations) == 1
        stock_mutation = trade_mutations[0]
        assert stock_mutation.unitPrice == Decimal("150.50")
        assert stock_mutation.mutation is True
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_trade_unit_price_none_when_zero(sample_ibkr_settings):
    """Test that unitPrice is None when trade_price == Decimal(0)."""
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from, period_to=period_to, account_settings_list=sample_ibkr_settings
    )

    xml_content = f"""
<FlexQueryResponse queryName="UnitPriceZeroTest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="{period_from}" toDate="{period_to}" period="Year" whenGenerated="2025-12-31T10:00:00">
      <Trades>
        <Trade transactionID="1" accountId="U1234567" assetCategory="STK" symbol="FREE" description="FREE STOCK" conid="999999" isin="US9999999999" issuerCountryCode="US" currency="USD" quantity="50" tradeDate="2025-03-15" settleDateTarget="2025-03-17" tradePrice="0" tradeMoney="0.00" buySell="BUY" ibCommission="0.00" netCash="0.00" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="FREE" description="FREE STOCK" conid="999999" isin="US9999999999" issuerCountryCode="US" currency="USD" position="50" markPrice="0.10" positionValue="5.00" reportDate="{period_to}" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0"/>
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement.listOfSecurities is not None
        securities = tax_statement.listOfSecurities.depot[0].security
        free_stock = next(security for security in securities if security.isin == "US9999999999")

        # Verify the trade mutation has unitPrice set to None when price equals 0
        trade_mutations = [s for s in free_stock.stock if s.mutation]
        assert len(trade_mutations) == 1
        stock_mutation = trade_mutations[0]
        assert stock_mutation.unitPrice is None
        assert stock_mutation.mutation is True
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_trade_unit_price_various_nonzero_and_zero_prices(sample_ibkr_settings):
    """Test that unitPrice is correctly set for various trade prices including zero."""
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    xml_content = f"""
<FlexQueryResponse queryName="UnitPriceMixedTest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="{period_from}" toDate="{period_to}" period="Year" whenGenerated="2025-12-31T10:00:00">
      <Trades>
        <Trade transactionID="1" accountId="U1234567" assetCategory="STK" symbol="HIGH" description="HIGH PRICE" conid="1" isin="US0000000001" issuerCountryCode="US" currency="USD" quantity="1" tradeDate="2025-01-10" settleDateTarget="2025-01-14" tradePrice="9999.99" tradeMoney="9999.99" buySell="BUY" ibCommission="-1.00" netCash="-10000.99" />
        <Trade transactionID="2" accountId="U1234567" assetCategory="STK" symbol="LOW" description="LOW PRICE" conid="2" isin="US0000000002" issuerCountryCode="US" currency="USD" quantity="1000" tradeDate="2025-01-10" settleDateTarget="2025-01-14" tradePrice="0.50" tradeMoney="500.00" buySell="BUY" ibCommission="-1.00" netCash="-501.00" />
        <Trade transactionID="3" accountId="U1234567" assetCategory="STK" symbol="ZERO" description="ZERO PRICE" conid="3" isin="US0000000003" issuerCountryCode="US" currency="USD" quantity="100" tradeDate="2025-01-10" settleDateTarget="2025-01-14" tradePrice="0" tradeMoney="0.00" buySell="BUY" ibCommission="0.00" netCash="0.00" />
        <Trade transactionID="4" accountId="U1234567" assetCategory="STK" symbol="FRAC" description="FRACTIONAL" conid="4" isin="US0000000004" issuerCountryCode="US" currency="USD" quantity="100" tradeDate="2025-01-10" settleDateTarget="2025-01-14" tradePrice="0.01" tradeMoney="1.00" buySell="BUY" ibCommission="0.00" netCash="-1.00" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="HIGH" description="HIGH PRICE" conid="1" isin="US0000000001" issuerCountryCode="US" currency="USD" position="1" markPrice="10000.00" positionValue="10000.00" reportDate="{period_to}" />
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="LOW" description="LOW PRICE" conid="2" isin="US0000000002" issuerCountryCode="US" currency="USD" position="1000" markPrice="0.55" positionValue="550.00" reportDate="{period_to}" />
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="ZERO" description="ZERO PRICE" conid="3" isin="US0000000003" issuerCountryCode="US" currency="USD" position="100" markPrice="0.10" positionValue="10.00" reportDate="{period_to}" />
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="FRAC" description="FRACTIONAL" conid="4" isin="US0000000004" issuerCountryCode="US" currency="USD" position="100" markPrice="0.02" positionValue="2.00" reportDate="{period_to}" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0"/>
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement.listOfSecurities is not None
        securities = tax_statement.listOfSecurities.depot[0].security

        # Find each security by ISIN and check their unitPrice values
        high = next(s for s in securities if s.isin == "US0000000001")
        low = next(s for s in securities if s.isin == "US0000000002")
        zero = next(s for s in securities if s.isin == "US0000000003")
        frac = next(s for s in securities if s.isin == "US0000000004")

        # High price: should have unitPrice set
        high_mutation = next(s for s in high.stock if s.mutation)
        assert high_mutation.unitPrice == Decimal("9999.99")

        # Low price: should have unitPrice set
        low_mutation = next(s for s in low.stock if s.mutation)
        assert low_mutation.unitPrice == Decimal("0.50")

        # Zero price: should have unitPrice as None
        zero_mutation = next(s for s in zero.stock if s.mutation)
        assert zero_mutation.unitPrice is None

        # Fractional non-zero price: should have unitPrice set
        frac_mutation = next(s for s in frac.stock if s.mutation)
        assert frac_mutation.unitPrice == Decimal("0.01")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_broker_interest_paid_debit_creates_bank_payment(caplog):
    """Test that negative broker interest payments with '<CURRENCY> DEBIT INT FOR' description create bank payments."""
    xml_content = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Broker Interest Paid" currency="USD" amount="-2.01" description="USD DEBIT INT FOR OCT-2025" conid="" symbol="" dateTime="2025-11-05T00:00:00" assetCategory="" levelOfDetail="DETAIL" />
        <CashTransaction accountId="U1234567" type="Broker Interest Paid" currency="EUR" amount="-1.50" description="EUR DEBIT INT FOR SEP-2025" conid="" symbol="" dateTime="2025-10-05T00:00:00" assetCategory="" levelOfDetail="DETAIL" />
        <CashTransaction accountId="U1234567" type="Broker Interest Paid" currency="CHF" amount="-3.19" description="CHF CREDIT INT FOR AUG-2025" conid="" symbol="" dateTime="2025-09-04T00:00:00" assetCategory="" levelOfDetail="DETAIL" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" startingCash="100.00" endingCash="97.99" fromDate="2025-01-01" toDate="2025-12-31" />
        <CashReportCurrency accountId="U1234567" currency="EUR" startingCash="50.00" endingCash="48.50" fromDate="2025-01-01" toDate="2025-12-31" />
        <CashReportCurrency accountId="U1234567" currency="CHF" startingCash="100.00" endingCash="96.81" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

    with tempfile.NamedTemporaryFile(mode='w', suffix='.xml', delete=False) as tmp_file:
        tmp_file.write(xml_content)
        xml_file_path = tmp_file.name

    try:
        settings = [
            IbkrAccountSettings(
                account_number="U1234567",
                broker_name="Interactive Brokers",
                account_name_alias="Test Account",
                canton="ZH",
                full_name="Test User",
            )
        ]

        importer = IbkrImporter(
            period_from=date(2025, 1, 1),
            period_to=date(2025, 12, 31),
            account_settings_list=settings,
        )

        import logging

        caplog.set_level(logging.WARNING)

        tax_statement = importer.import_files([xml_file_path])

        # Check that bank accounts exist
        assert tax_statement.listOfBankAccounts is not None
        bank_accounts = tax_statement.listOfBankAccounts.bankAccount

        # Check USD DEBIT INT FOR creates a bank payment
        usd_account = next((ba for ba in bank_accounts if ba.bankAccountCurrency == "USD"), None)
        assert usd_account is not None, "USD bank account should exist"

        usd_debit_payment = next(
            (p for p in usd_account.payment if "USD DEBIT INT FOR OCT-2025" in p.name), None
        )
        assert usd_debit_payment is not None, "USD DEBIT INT FOR should create a bank payment"
        assert usd_debit_payment.amount == Decimal("-2.01")

        # Check EUR DEBIT INT FOR creates a bank payment
        eur_account = next((ba for ba in bank_accounts if ba.bankAccountCurrency == "EUR"), None)
        assert eur_account is not None, "EUR bank account should exist"

        eur_debit_payment = next(
            (p for p in eur_account.payment if "EUR DEBIT INT FOR SEP-2025" in p.name), None
        )
        assert eur_debit_payment is not None, "EUR DEBIT INT FOR should create a bank payment"
        assert eur_debit_payment.amount == Decimal("-1.50")

        # Check that CHF CREDIT INT FOR logs a warning and does NOT create a bank payment
        chf_account = next((ba for ba in bank_accounts if ba.bankAccountCurrency == "CHF"), None)
        assert chf_account is not None, "CHF bank account should exist"

        chf_payment = next((p for p in chf_account.payment if "CHF CREDIT INT FOR" in p.name), None)
        assert chf_payment is None, "CHF CREDIT INT FOR should NOT create a bank payment"

        # Check that a warning was logged for the CHF transaction
        assert any(
            "CHF CREDIT INT FOR AUG-2025" in record.message and "is not handled" in record.message
            for record in caplog.records
        ), "Warning should be logged for CHF CREDIT INT FOR"

    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_cancelled_out_transfer_is_allowed_and_labelled(sample_ibkr_settings):
    """
    Cancelled OUT transfers (code="Ca") have a positive quantity despite direction=OUT.
    They should not raise a ValueError and should have "(Cancelled)" appended to the mutation name.
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_TRANSFER_CANCELLED_OUT)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        depot = tax_statement.listOfSecurities.depot[0]
        vwo_sec = next(
            (s for s in depot.security if "VWO" in s.securityName),
            None,
        )
        assert vwo_sec is not None
        mutations = [s for s in vwo_sec.stock if s.mutation]
        assert len(mutations) == 3

        cancelled_mutation = next((m for m in mutations if "(Cancelled)" in (m.name or "")), None)
        assert cancelled_mutation is not None
        assert cancelled_mutation.quantity == Decimal("58")

        non_cancelled_mutations = [m for m in mutations if "(Cancelled)" not in (m.name or "")]
        assert len(non_cancelled_mutations) == 2
        assert all(m.quantity == Decimal("-58") for m in non_cancelled_mutations)
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


# Short position: AAPL was sold short (sell first, buy back later).
# At year-end the open position is negative (-5 shares).
SAMPLE_IBKR_FLEX_XML_SHORT_POSITION = """
<FlexQueryResponse queryName="ShortPositionQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Trades>
        <Trade transactionID="9001" accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" issuerCountryCode="IE" currency="USD" quantity="-5" tradeDate="2025-06-10" settleDateTarget="2025-06-12" tradePrice="200.00" tradeMoney="-1000.00" buySell="SELL" ibCommission="-0.50" ibCommissionCurrency="USD" netCash="999.50" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="AAPL" description="APPLE INC" conid="265598" isin="US0378331005" issuerCountryCode="IE" currency="USD" position="-5" markPrice="210.00" positionValue="-1050.00" reportDate="2025-12-31" side="Short" levelOfDetail="SUMMARY" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="999.50" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_short_stock_position_propagates_negative_balance(sample_ibkr_settings):
    """
    A short stock position (negative OpenPosition) is propagated as-is.
    The IBKR importer is unopinionated: it surfaces whatever the Flex
    report contains. Sanity-checking now lives in
    :class:`CleanupCalculator` which logs a warning rather than raising.
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_SHORT_POSITION)
        xml_file_path = tmp_file.name

    try:
        statement = importer.import_files([xml_file_path])
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)

    assert statement.listOfSecurities is not None
    securities = [sec for depot in statement.listOfSecurities.depot for sec in depot.security]
    aapl = next(sec for sec in securities if sec.isin == "US0378331005")
    closing_balances = [
        s.quantity for s in aapl.stock if not s.mutation and s.referenceDate == date(2026, 1, 1)
    ]
    assert closing_balances == [Decimal("-5")]


# OPT/C call-spread: both legs expire/close intra-year (2025-01-22, expiry 2025-01-24).
# BE 24JAN25 26 C (conid 746386368): two BUY executions (same orderId → aggregated to +2).
#   No OpenPosition → closing=0.  tentative_opening = 0 - 2 = -2 → capped at 0 with warning.
# BE 24JAN25 29 C (conid 746386727): two SELL executions (same orderId → aggregated to -2).
#   No OpenPosition → closing=0.  tentative_opening = 0 - (-2) = +2 → clean.
SAMPLE_IBKR_FLEX_XML_OPT_C_SPREAD = """
<FlexQueryResponse queryName="OptCSpreadQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Trades>
        <Trade accountId="U1234567" currency="USD" assetCategory="OPT" subCategory="C" symbol="BE    250124C00026000" description="BE 24JAN25 26 C" conid="746386368" securityID="" isin="" issuerCountryCode="" tradeID="7167389262" multiplier="100" strike="26" expiry="20250124" putCall="C" tradeDate="20250122" settleDateTarget="20250123" quantity="1" tradePrice="0.7" tradeMoney="70" buySell="BUY" ibCommission="-0.30525" ibCommissionCurrency="USD" netCash="-70.30525" ibOrderID="3758992887" transactionID="31001044544" levelOfDetail="EXECUTION" />
        <Trade accountId="U1234567" currency="USD" assetCategory="OPT" subCategory="C" symbol="BE    250124C00026000" description="BE 24JAN25 26 C" conid="746386368" securityID="" isin="" issuerCountryCode="" tradeID="7167390223" multiplier="100" strike="26" expiry="20250124" putCall="C" tradeDate="20250122" settleDateTarget="20250123" quantity="1" tradePrice="0.7" tradeMoney="70" buySell="BUY" ibCommission="-0.35525" ibCommissionCurrency="USD" netCash="-70.35525" ibOrderID="3758992887" transactionID="31001045134" levelOfDetail="EXECUTION" />
        <Trade accountId="U1234567" currency="USD" assetCategory="OPT" subCategory="C" symbol="BE    250124C00029000" description="BE 24JAN25 29 C" conid="746386727" securityID="" isin="" issuerCountryCode="" tradeID="7167565511" multiplier="100" strike="29" expiry="20250124" putCall="C" tradeDate="20250122" settleDateTarget="20250123" quantity="-1" tradePrice="0.06" tradeMoney="-6" buySell="SELL" ibCommission="-0.3082068" ibCommissionCurrency="USD" netCash="5.6917932" ibOrderID="3759103819" transactionID="31001303208" levelOfDetail="EXECUTION" />
        <Trade accountId="U1234567" currency="USD" assetCategory="OPT" subCategory="C" symbol="BE    250124C00029000" description="BE 24JAN25 29 C" conid="746386727" securityID="" isin="" issuerCountryCode="" tradeID="7167567743" multiplier="100" strike="29" expiry="20250124" putCall="C" tradeDate="20250122" settleDateTarget="20250123" quantity="-1" tradePrice="0.06" tradeMoney="-6" buySell="SELL" ibCommission="-0.0582068" ibCommissionCurrency="USD" netCash="5.9417932" ibOrderID="3759103819" transactionID="31001303708" levelOfDetail="EXECUTION" />
      </Trades>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# OPT/P still open at year-end: bought 2025-02-27, expires 2026-01-16.
# CBOE 16JAN26 150 P (conid 666235415): BUY +1 → OpenPosition +1 at 2025-12-31.
# opening=0, mutation=+1, closing=+1 → no negative balance.
SAMPLE_IBKR_FLEX_XML_OPT_P_OPEN = """
<FlexQueryResponse queryName="OptPOpenQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <Trades>
        <Trade accountId="U1234567" currency="USD" assetCategory="OPT" subCategory="P" symbol="CBOE  260116P00150000" description="CBOE 16JAN26 150 P" conid="666235415" securityID="" isin="" issuerCountryCode="" tradeID="7327996184" multiplier="100" strike="150" expiry="20260116" putCall="P" tradeDate="20250227" settleDateTarget="20250228" quantity="1" tradePrice="2.2" tradeMoney="220" buySell="BUY" ibCommission="-1.05525" ibCommissionCurrency="USD" netCash="-221.05525" ibOrderID="3856460807" transactionID="31600220491" levelOfDetail="EXECUTION" />
      </Trades>
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="OPT" subCategory="P" symbol="CBOE  260116P00150000" description="CBOE 16JAN26 150 P" conid="666235415" isin="" issuerCountryCode="" currency="USD" position="1" markPrice="2.1781" positionValue="217.81" multiplier="100" reportDate="2025-12-31" levelOfDetail="SUMMARY" />
      </OpenPositions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_opt_c_spread_closes_intra_year(sample_ibkr_settings):
    """
    OPT/C call spread where both legs open and close within the year.

    BE 24JAN25 26 C (long leg): two BUY executions on the same orderId are
    aggregated into a single +2 mutation.  No OpenPosition → closing balance 0.
    The tentative opening (0 - 2 = -2) is capped to 0 silently; no error is
    raised because asset category is OPT/C.  No opening balance entry is
    written (opening == 0).

    BE 24JAN25 29 C (short leg): two SELL executions on the same orderId are
    aggregated into -2.  No OpenPosition → closing balance 0; tentative
    opening = 0 - (-2) = +2.  Opening balance entry written at period start.
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)
    end_plus_one = period_to + timedelta(days=1)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_OPT_C_SPREAD)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement is not None
        depot = tax_statement.listOfSecurities.depot[0]
        security_names = {s.securityName for s in depot.security}
        assert "BE 24JAN25 26 C (BE    250124C00026000)" in security_names
        assert "BE 24JAN25 29 C (BE    250124C00029000)" in security_names

        # Long leg: two BUY executions with same orderId → aggregated to +2
        long_leg = next(s for s in depot.security if "26 C" in s.securityName)
        assert long_leg.securityCategory == "OPTION"
        mutations = [s for s in long_leg.stock if s.mutation]
        assert len(mutations) == 1
        assert mutations[0].quantity == Decimal("2")
        assert mutations[0].referenceDate == date(2025, 1, 22)

        # Closing balance of 0 written at end+1
        closing_long = next(
            s for s in long_leg.stock if not s.mutation and s.referenceDate == end_plus_one
        )
        assert closing_long.quantity == Decimal("0")

        # Short leg: two SELL executions with same orderId → aggregated to -2
        short_leg = next(s for s in depot.security if "29 C" in s.securityName)
        assert short_leg.securityCategory == "OPTION"
        mutations_short = [s for s in short_leg.stock if s.mutation]
        assert len(mutations_short) == 1
        assert mutations_short[0].quantity == Decimal("-2")
        assert mutations_short[0].referenceDate == date(2025, 1, 22)
        # Opening balance inferred as +2 → written at period start
        opening = next(
            s for s in short_leg.stock if not s.mutation and s.referenceDate == period_from
        )
        assert opening.quantity == Decimal("2")
        # Closing balance of 0 written at end+1
        closing_short = next(
            s for s in short_leg.stock if not s.mutation and s.referenceDate == end_plus_one
        )
        assert closing_short.quantity == Decimal("0")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


def test_opt_p_open_at_year_end(sample_ibkr_settings):
    """
    OPT/P put option bought intra-year and still open at year-end.

    CBOE 16JAN26 150 P: BUY +1 on 2025-02-27, expires 2026-01-16.
    OpenPosition reports position=+1 at 2025-12-31.
    Expected: opening balance 0, one +1 mutation, closing balance +1.
    No negative balance at any point.
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_OPT_P_OPEN)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement is not None
        depot = tax_statement.listOfSecurities.depot[0]
        assert len(depot.security) == 1

        put_opt = depot.security[0]
        assert "CBOE 16JAN26 150 P" in put_opt.securityName
        assert put_opt.securityCategory == "OPTION"
        assert put_opt.currency == "USD"

        mutations = [s for s in put_opt.stock if s.mutation]
        assert len(mutations) == 1
        assert mutations[0].quantity == Decimal("1")
        assert mutations[0].referenceDate == date(2025, 2, 27)

        end_plus_one = period_to + timedelta(days=1)
        closing = next(
            s for s in put_opt.stock if not s.mutation and s.referenceDate == end_plus_one
        )
        assert closing.quantity == Decimal("1")

        # No opening balance entry needed (position was 0 at period start)
        assert not any(not s.mutation and s.referenceDate == period_from for s in put_opt.stock)
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


# ADR Fee transaction - should be ignored even though it has a security conid
SAMPLE_IBKR_FLEX_XML_ADR_FEE = """
<FlexQueryResponse queryName="ADRFeeQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" subCategory="ADR" symbol="XNET" description="XNET INC" conid="157874416" isin="US98419E1082" currency="USD" position="5714" markPrice="2.00" positionValue="11428.00" reportDate="2025-12-31" />
      </OpenPositions>
      <CashTransactions>
        <CashTransaction currency="USD" symbol="XNET" description="XNET(98419E108) ADR Fee USD 0.02 PER SHARE - FEE" conid="157874416" isin="US98419E1082" dateTime="20250909;202000" amount="-114.36" type="Other Fees" accountId="U1234567" acctAlias="" model="Independent" fxRateToBase="1" assetCategory="STK" subCategory="ADR" securityID="US98419E1082" securityIDType="ISIN" cusip="98419E108" figi="BBG001QWYTJ7" listingExchange="NASDAQ" underlyingConid="" underlyingSymbol="XNET" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="CN" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" settleDate="20250909" availableForTradingDate="" tradeID="" code="" transactionID="34926756516" reportDate="20250912" exDate="" clientReference="" actionID="" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="0" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_security_linked_adr_fee_is_ignored(sample_ibkr_settings):
    """
    ADR fees are security-linked fees (have a conid) but should be ignored
    like other fees. This test verifies that fees associated with securities
    do not create SecurityPayment objects that would cause reconciliation mismatches.

    See issue: "Payment reconciliation: IBKR ADR Fee shown as mismatch"
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_ADR_FEE)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement is not None
        depot = tax_statement.listOfSecurities.depot[0]
        assert len(depot.security) == 1

        # Security should exist due to OpenPosition
        xnet_sec = depot.security[0]
        assert "XNET" in xnet_sec.securityName
        assert xnet_sec.isin == "US98419E1082"

        # ADR fee should NOT create a SecurityPayment
        assert len(xnet_sec.payment) == 0, "ADR fee should not create a SecurityPayment"

        # Verify closing balance exists from OpenPosition
        end_plus_one = period_to + timedelta(days=1)
        closing = next(
            (s for s in xnet_sec.stock if not s.mutation and s.referenceDate == end_plus_one), None
        )
        assert closing is not None
        assert closing.quantity == Decimal("5714")
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


SAMPLE_IBKR_FLEX_XML_PAYMENT_IN_LIEU = """
<FlexQueryResponse queryName="TestQuery" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <OpenPositions>
        <OpenPosition accountId="U1234567" assetCategory="STK" symbol="AIRC" description="APARTMENT INCOME REIT CORP" conid="456398961" isin="US03938L2034" issuerCountryCode="US" currency="USD" position="100" markPrice="30.00" positionValue="3000.00" reportDate="2025-12-31" />
      </OpenPositions>
      <CashTransactions>
        <CashTransaction accountId="U1234567" type="Payment In Lieu Of Dividends" currency="USD" amount="35.00" description="AIRC(US03938L2034) Payment in Lieu of Dividend" conid="456398961" symbol="AIRC" isin="US03938L2034" dateTime="20250606;202000" assetCategory="STK" levelOfDetail="DETAIL" />
        <CashTransaction accountId="U1234567" type="Dividends" currency="USD" amount="65.00" description="AIRC(US03938L2034) Cash Dividend USD 0.45 per Share (Ordinary Dividend)" conid="456398961" symbol="AIRC" isin="US03938L2034" dateTime="20250904;202000" assetCategory="STK" levelOfDetail="DETAIL" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="100" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_payment_in_lieu_of_dividends_is_marked_as_securities_lending(sample_ibkr_settings):
    """
    'Payment In Lieu Of Dividends' cash transactions must have securitiesLending=True
    on the resulting SecurityPayment so that DA-1 withholding is not wrongly claimed
    for payments where no withholding was actually deducted by the broker.

    See issue: "IBKR: Position with Payment In Lieu Of Dividends payments deduction
    wrongly classified as DA-1"
    """
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_PAYMENT_IN_LIEU)
        xml_file_path = tmp_file.name

    try:
        tax_statement = importer.import_files([xml_file_path])

        assert tax_statement is not None
        depot = tax_statement.listOfSecurities.depot[0]
        assert len(depot.security) == 1

        airc = depot.security[0]
        assert airc.isin == "US03938L2034"
        assert len(airc.payment) == 2

        # Find each payment by description keyword
        pil_payment = next(p for p in airc.payment if "Lieu" in p.name)
        div_payment = next(p for p in airc.payment if "Dividend" in p.name and "Lieu" not in p.name)

        # Payment In Lieu must be flagged as securitiesLending
        assert pil_payment.securitiesLending is True

        # Ordinary dividend must NOT be flagged as securitiesLending
        assert div_payment.securitiesLending is None
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)


# --------------------------------------------------------------------------- #
#  Issue #308: Corrections flex – withholding-tax reversals for bond ETFs
# --------------------------------------------------------------------------- #

# Main flex covering tax year 2025 – contains the original -61.83 USD
# withholding on a BND dividend.
SAMPLE_IBKR_FLEX_XML_BND_MAIN = """
<FlexQueryResponse queryName="BNDMain" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U12345678" fromDate="2025-01-01" toDate="2025-12-31" period="Year" whenGenerated="2026-01-15T10:00:00">
      <OpenPositions>
        <OpenPosition accountId="U12345678" assetCategory="STK" subCategory="ETF" symbol="BND" description="VANGUARD TOTAL BOND MARKET" conid="43645828" securityID="US9219378356" securityIDType="ISIN" cusip="921937835" isin="US9219378356" issuerCountryCode="US" currency="USD" position="254" markPrice="70.00" positionValue="17780.00" reportDate="2025-12-31" />
      </OpenPositions>
      <CashTransactions>
        <CashTransaction accountId="U12345678" acctAlias="" model="" currency="USD" fxRateToBase="0.81028" assetCategory="STK" subCategory="ETF" symbol="BND" description="BND(US9219378356) CASH DIVIDEND USD 0.243631 PER SHARE - US TAX" conid="43645828" securityID="US9219378356" securityIDType="ISIN" cusip="921937835" isin="US9219378356" figi="BBG000BZZS63" listingExchange="NASDAQ" underlyingConid="" underlyingSymbol="BND" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20251105;202000" settleDate="20251105" availableForTradingDate="" amount="-61.83" type="Withholding Tax" tradeID="" code="" transactionID="36059967158" reportDate="20251105" exDate="" clientReference="" actionID="148268670" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0"/>
        <CashTransaction accountId="U12345678" acctAlias="" model="" currency="USD" fxRateToBase="0.81028" assetCategory="STK" subCategory="ETF" symbol="BND" description="BND(US9219378356) CASH DIVIDEND USD 0.243631 PER SHARE (Ordinary Dividend)" conid="43645828" securityID="US9219378356" securityIDType="ISIN" cusip="921937835" isin="US9219378356" figi="BBG000BZZS63" listingExchange="NASDAQ" underlyingConid="" underlyingSymbol="BND" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20251105;202000" settleDate="20251105" availableForTradingDate="" amount="61.88" type="Dividends" tradeID="" code="" transactionID="36059967157" reportDate="20251105" exDate="" clientReference="" actionID="148268670" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0"/>
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U12345678" currency="USD" startingCash="0" endingCash="100.00" fromDate="2025-01-01" toDate="2025-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""

# Corrections flex covering Jan–Mar 2026 – contains reversal (+61.83) and
# reduced re-withholding (-4.70), both with settleDate=2025-11-05.
SAMPLE_IBKR_FLEX_XML_BND_CORRECTIONS = """
<FlexQueryResponse queryName="BNDCorrections" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U12345678" fromDate="2026-01-01" toDate="2026-03-31" period="Custom" whenGenerated="2026-04-01T10:00:00">
      <CashTransactions>
        <CashTransaction accountId="U12345678" acctAlias="" model="" currency="USD" fxRateToBase="0.77527" assetCategory="STK" subCategory="ETF" symbol="BND" description="BND(US9219378356) CASH DIVIDEND USD 0.243631 PER SHARE - US TAX" conid="43645828" securityID="US9219378356" securityIDType="ISIN" cusip="921937835" isin="US9219378356" figi="BBG000BZZS63" listingExchange="NASDAQ" underlyingConid="" underlyingSymbol="BND" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20251105;202000" settleDate="20251105" availableForTradingDate="" amount="61.83" type="Withholding Tax" tradeID="" code="" transactionID="37763983470" reportDate="20260203" exDate="" clientReference="" actionID="148268670" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0"/>
        <CashTransaction accountId="U12345678" acctAlias="" model="" currency="USD" fxRateToBase="0.77527" assetCategory="STK" subCategory="ETF" symbol="BND" description="BND(US9219378356) CASH DIVIDEND USD 0.243631 PER SHARE - US TAX" conid="43645828" securityID="US9219378356" securityIDType="ISIN" cusip="921937835" isin="US9219378356" figi="BBG000BZZS63" listingExchange="NASDAQ" underlyingConid="" underlyingSymbol="BND" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20251105;202000" settleDate="20251105" availableForTradingDate="" amount="-4.70" type="Withholding Tax" tradeID="" code="" transactionID="37763983487" reportDate="20260203" exDate="" clientReference="" actionID="148268670" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0"/>
        <CashTransaction accountId="U12345678" acctAlias="" model="" currency="USD" fxRateToBase="0.77527" assetCategory="STK" subCategory="ETF" symbol="BND" description="BND(US9219378356) UNRELATED 2026 DIVIDEND" conid="43645828" securityID="US9219378356" securityIDType="ISIN" cusip="921937835" isin="US9219378356" figi="BBG000BZZS63" listingExchange="NASDAQ" underlyingConid="" underlyingSymbol="BND" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="" dateTime="20260205;202000" settleDate="20260205" availableForTradingDate="" amount="-10.00" type="Withholding Tax" tradeID="" code="" transactionID="99999999999" reportDate="20260205" exDate="" clientReference="" actionID="999999999" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0"/>
      </CashTransactions>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_ibkr_corrections_flex_imports_withholding_reversals(sample_ibkr_settings):
    """Corrections flex withholding-tax entries with settleDate in the tax year
    are imported and netted against the original deduction (issue #308)."""
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    settings = [
        IbkrAccountSettings(
            account_number="U12345678",
            broker_name="Interactive Brokers",
            account_name_alias="Test",
            canton="ZH",
            full_name="Test User",
        )
    ]
    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as f_main:
        f_main.write(SAMPLE_IBKR_FLEX_XML_BND_MAIN)
        main_path = f_main.name
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as f_corr:
        f_corr.write(SAMPLE_IBKR_FLEX_XML_BND_CORRECTIONS)
        corr_path = f_corr.name

    try:
        tax_statement = importer.import_files([main_path], corrections_filenames=[corr_path])
        assert tax_statement is not None
        depot = tax_statement.listOfSecurities.depot[0]
        bnd_sec = next(s for s in depot.security if "BND" in s.securityName)

        # Original flex: 1 dividend + 1 withholding
        # Corrections: 2 entries (reversal + new withholding) – the 2026
        # dividend entry (settleDate 2026-02-05) must NOT be imported.
        wht_payments = [
            p
            for p in bnd_sec.payment
            if p.nonRecoverableTaxAmountOriginal is not None or p.withHoldingTaxClaim is not None
        ]

        # Net withholding should sum to 4.70 USD
        net_wht = sum(
            (p.nonRecoverableTaxAmountOriginal or Decimal("0"))
            + (p.withHoldingTaxClaim or Decimal("0"))
            for p in wht_payments
        )
        assert net_wht == Decimal("4.70"), f"Expected net WHT 4.70, got {net_wht}"

        # The 2026-02-05 entry must not appear (settleDate outside tax year)
        all_dates = [p.paymentDate for p in bnd_sec.payment]
        assert date(2026, 2, 5) not in all_dates

    finally:
        os.remove(main_path)
        os.remove(corr_path)


def test_ibkr_corrections_flex_skips_out_of_period_transactions(sample_ibkr_settings):
    """Corrections flex entries whose settleDate is outside the tax year
    must be excluded."""
    period_from = date(2025, 1, 1)
    period_to = date(2025, 12, 31)

    settings = [
        IbkrAccountSettings(
            account_number="U12345678",
            broker_name="Interactive Brokers",
            account_name_alias="Test",
            canton="ZH",
            full_name="Test User",
        )
    ]
    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as f_main:
        f_main.write(SAMPLE_IBKR_FLEX_XML_BND_MAIN)
        main_path = f_main.name
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as f_corr:
        f_corr.write(SAMPLE_IBKR_FLEX_XML_BND_CORRECTIONS)
        corr_path = f_corr.name

    try:
        # Import without corrections
        tax_without_corr = importer.import_files([main_path])
        bnd_without = next(
            s
            for d in tax_without_corr.listOfSecurities.depot
            for s in d.security
            if "BND" in s.securityName
        )
        payments_without = len(bnd_without.payment)

        # Import with corrections
        importer2 = IbkrImporter(
            period_from=period_from,
            period_to=period_to,
            account_settings_list=settings,
        )
        tax_with_corr = importer2.import_files([main_path], corrections_filenames=[corr_path])
        bnd_with = next(
            s
            for d in tax_with_corr.listOfSecurities.depot
            for s in d.security
            if "BND" in s.securityName
        )
        payments_with = len(bnd_with.payment)

        # Corrections should add exactly 2 payments (reversal + re-withholding)
        # The 3rd entry in the corrections file (2026 dividend) is excluded
        assert payments_with == payments_without + 2

    finally:
        os.remove(main_path)
        os.remove(corr_path)


SAMPLE_IBKR_FLEX_XML_BOND_INTEREST = """
<FlexQueryResponse queryName="BondInterest" type="AF">
  <FlexStatements count="1">
    <FlexStatement accountId="U1234567" fromDate="2023-01-01" toDate="2023-12-31" period="Year" whenGenerated="2024-01-15T10:00:00">
      <CashTransactions>
        <CashTransaction accountId="U1234567" acctAlias="" model="" currency="USD" fxRateToBase="1" assetCategory="BOND" subCategory="Govt" symbol="T 3 7/8 08/15/33" description="BOND COUPON PAYMENT (T 3 7/8 08/15/33 - United States Treasury T 3 7/8 08/15/33)" conid="647589171" securityID="US91282CHT18" securityIDType="ISIN" cusip="91282CHT1" isin="US91282CHT18" figi="BBG01HQWRSG4" listingExchange="" underlyingConid="" underlyingSymbol="T" underlyingSecurityID="" underlyingListingExchange="" issuer="" issuerCountryCode="US" multiplier="1" strike="" expiry="" putCall="" principalAdjustFactor="1" dateTime="2023-02-17" settleDate="2023-02-17" availableForTradingDate="" amount="1937.5" type="Bond Interest Received" dividendType="" tradeID="" code="" transactionID="38088293515" reportDate="2023-02-18" exDate="" clientReference="" actionID="" levelOfDetail="DETAIL" serialNumber="" deliveryType="" commodityType="" fineness="0.0" weight="0.0" />
      </CashTransactions>
      <CashReport>
        <CashReportCurrency accountId="U1234567" currency="USD" endingCash="1937.5" fromDate="2023-01-01" toDate="2023-12-31" />
      </CashReport>
    </FlexStatement>
  </FlexStatements>
</FlexQueryResponse>
"""


def test_bond_interest_import_succeeds(sample_ibkr_settings):
    """Importing bond interest cash transactions should succeed and create a BOND security."""
    period_from = date(2023, 1, 1)
    period_to = date(2023, 12, 31)

    importer = IbkrImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=sample_ibkr_settings,
    )

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".xml") as tmp_file:
        tmp_file.write(SAMPLE_IBKR_FLEX_XML_BOND_INTEREST)
        xml_file_path = tmp_file.name

    try:
        statement = importer.import_files([xml_file_path])
        assert statement is not None

        # Verify the security of category BOND was created
        securities = [s for d in statement.listOfSecurities.depot for s in d.security]
        assert len(securities) == 1
        bond_sec = securities[0]
        assert bond_sec.securityCategory == "BOND"
        assert bond_sec.isin == "US91282CHT18"
        assert (
            bond_sec.securityName == "BOND COUPON PAYMENT (T 3 7/8 ...08/15/33) (T 3 7/8 08/15/33)"
        )

        # Verify the bond interest payment was correctly created
        assert len(bond_sec.payment) == 1
        payment = bond_sec.payment[0]
        assert payment.amount == Decimal("1937.5")
        assert payment.amountCurrency == "USD"
        assert payment.paymentDate == date(2023, 2, 17)
    finally:
        if os.path.exists(xml_file_path):
            os.remove(xml_file_path)
